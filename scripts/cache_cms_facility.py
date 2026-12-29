"""Cache one facility's REAL public facts (CMS Provider Data + HCRIS cost report) for offline demo.

    apps/dashboard/.venv/bin/python scripts/cache_cms_facility.py 035100

Writes data/cms-cache/<ccn>.json with: profile (Provider Information), owners (Ownership),
penalties, health citations (Health Deficiencies, summary fields only, never narrative text),
and the FY2024 cost-report record from data/cost-reports/az-2024.json. Every block keeps its
source URL and the time it was fetched.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

REPO = Path(__file__).resolve().parents[1]
OUT_DIR = REPO / "data" / "cms-cache"
BASE = "https://data.cms.gov/provider-data/api/1/datastore/query/{id}/0"
DATASETS = {
    "profile": ("4pq5-n9py", "Provider Information"),
    "owners": ("y2hd-n93e", "Ownership"),
    "penalties": ("g6vv-u9sr", "Penalties"),
    "citations": ("r5ix-sfxw", "Health Deficiencies"),
}
PROFILE_FIELDS = [
    "cms_certification_number_ccn", "provider_name", "provider_address", "citytown", "state", "zip_code",
    "countyparish", "ownership_type", "legal_business_name", "chain_name", "number_of_facilities_in_chain",
    "number_of_certified_beds", "average_number_of_residents_per_day", "overall_rating",
    "health_inspection_rating", "qm_rating", "staffing_rating", "abuse_icon", "special_focus_status",
    "provider_changed_ownership_in_last_12_months", "rating_cycle_1_standard_survey_health_date",
    "rating_cycle_1_total_number_of_health_deficiencies", "number_of_fines",
    "total_amount_of_fines_in_dollars", "total_number_of_penalties", "latitude", "longitude", "processing_date",
]
CITATION_FIELDS = ["survey_date", "survey_type", "deficiency_category", "deficiency_tag_number",
                   "scope_severity_code", "deficiency_corrected", "complaint_deficiency"]


def fetch(dataset_id: str, ccn: str) -> tuple[list[dict], str]:
    url = BASE.format(id=dataset_id) + "?" + urlencode({
        "conditions[0][property]": "cms_certification_number_ccn",
        "conditions[0][value]": ccn, "conditions[0][operator]": "=", "limit": 500})
    r = httpx.get(url, timeout=120)
    r.raise_for_status()
    return r.json().get("results", []), url


def main(ccn: str) -> None:
    out: dict = {"ccn": ccn, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sources": {}}
    for key, (did, title) in DATASETS.items():
        rows, url = fetch(did, ccn)
        out["sources"][key] = {"dataset": f"CMS Provider Data Catalog: {title}",
                               "dataset_url": f"https://data.cms.gov/provider-data/dataset/{did}", "query_url": url}
        if key == "profile":
            out["profile"] = {k: rows[0].get(k) for k in PROFILE_FIELDS} if rows else None
        elif key == "owners":
            out["owners"] = [{k: r.get(k) for k in ("role_played_by_owner_or_manager_in_facility", "owner_type",
                              "owner_name", "ownership_percentage", "association_date")} for r in rows]
        elif key == "penalties":
            out["penalties"] = [{k: r.get(k) for k in ("penalty_date", "penalty_type", "fine_amount")} for r in rows]
        else:
            out["citations"] = [{k: r.get(k) for k in CITATION_FIELDS} for r in rows]
    cr = json.loads((REPO / "data" / "cost-reports" / "az-2024.json").read_text())
    out["cost_report"] = next((f for f in cr["facilities"] if f["ccn"] == ccn), None)
    out["sources"]["cost_report"] = {"dataset": cr["_meta"]["dataset"], "dataset_url": cr["_meta"]["source"],
                                     "method": "scripts/hcris_extract_az.py"}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{ccn}.json"
    path.write_text(json.dumps(out, indent=1) + "\n")
    p = out["profile"] or {}
    print(f"wrote {path.relative_to(REPO)}: {p.get('provider_name')} · {len(out['owners'])} owner rows · "
          f"{len(out['penalties'])} penalties · {len(out['citations'])} citations · cost report "
          f"{'yes' if out['cost_report'] else 'no'}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "035100")
