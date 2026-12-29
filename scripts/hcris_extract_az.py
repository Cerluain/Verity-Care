"""Extract Arizona SNF cost-report facts from the raw CMS HCRIS file (proof of method).

Source: https://downloads.cms.gov/FILES/HCRIS/SNF10FY2024.zip  (public, no key, ~96 MB)
Download it into an empty folder first, then:

    python3 -I scripts/hcris_extract_az.py /path/to/SNF10FY2024.zip data/cost-reports/az-2024.json

Per AZ facility (CCN prefix 03) it writes:
  - total resident days            S-3 Part I  line 1,  col 7
  - drugs charged to patients      Worksheet A line 49, col 7 (net expense)
  - related-party transactions     Worksheet A-8-1 Part A (item, cost centre,
                                   related org's cost col 4, amount facility recorded col 5,
                                   adjustment col 6) and Part B (owner, related org,
                                   % ownership, type of business)

HCRIS layout: rpt.csv (one row per report: rec no, ..., provider CCN),
nmrc.csv / alpha.csv rows = RPT_REC_NUM, WKSHT_CD, LINE_NUM, CLMN_NUM, VALUE.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import zipfile


def main(zip_path: str, out_path: str) -> None:
    z = zipfile.ZipFile(zip_path)
    names = {n.split("_")[-1].split(".")[0]: n for n in z.namelist()}  # rpt / nmrc / alpha

    reports: dict[str, dict] = {}
    with z.open(names["rpt"]) as f:
        for r in csv.reader(io.TextIOWrapper(f)):
            if r[2].startswith("03"):  # Arizona CCNs
                reports[r[0]] = {"ccn": r[2], "fy_begin": r[5], "fy_end": r[6], "rp_lines": {}, "rp_parties": {}}

    def rows(kind: str):
        with z.open(names[kind]) as f:
            for r in csv.reader(io.TextIOWrapper(f)):
                if r[0] in reports:
                    yield r

    for rec, ws, line, col, val in rows("nmrc"):
        rep = reports[rec]
        if (ws, line, col) == ("S300001", "00100", "00700"):
            rep["total_days"] = float(val)
        elif (ws, line, col) == ("A000000", "04900", "00700"):
            rep["drugs_net_expense"] = float(val)
        elif ws == "A810001":
            key = {"00400": "related_org_cost", "00500": "facility_recorded", "00600": "adjustment"}.get(col)
            if key:
                rep["rp_lines"].setdefault(line, {})[key] = float(val)
        elif ws == "A810002" and col in ("00300", "00500"):
            key = "pct_owner_in_provider" if col == "00300" else "pct_owner_in_related_org"
            rep["rp_parties"].setdefault(line, {})[key] = float(val)

    for rec, ws, line, col, val in rows("alpha"):
        rep = reports[rec]
        if ws == "A810001":
            key = {"00200": "cost_centre", "00300": "item"}.get(col)
            if key:
                rep["rp_lines"].setdefault(line, {})[key] = val
        elif ws == "A810002":
            key = {"00100": "symbol", "00200": "owner", "00400": "related_org", "00600": "business_type"}.get(col)
            if key:
                rep["rp_parties"].setdefault(line, {})[key] = val

    out = []
    for rec, rep in reports.items():
        lines = rep.pop("rp_lines")
        total = lines.pop("01000", None)  # line 10 = Part A total
        rep["related_party_total"] = total
        rep["related_party_lines"] = [dict(line=k, **v) for k, v in sorted(lines.items())]
        rep["related_parties"] = [dict(line=k, **v) for k, v in sorted(rep.pop("rp_parties").items())]
        if rep.get("total_days"):
            rep["drugs_per_resident_day"] = round(rep.get("drugs_net_expense", 0) / rep["total_days"], 2)
        out.append(dict(rpt_rec_num=rec, **rep))

    meta = {
        "source": "https://downloads.cms.gov/FILES/HCRIS/SNF10FY2024.zip",
        "dataset": "CMS HCRIS, SNF cost reports (form CMS-2540-10), FY2024 file",
        "note": "Facility-reported figures. A-8-1 adjustments are the facility's own disclosure of related-party costs above the related org's cost, as Medicare rules require.",
    }
    with open(out_path, "w") as f:
        json.dump({"_meta": meta, "facilities": out}, f, indent=1)
    print(f"wrote {len(out)} AZ reports -> {out_path}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
