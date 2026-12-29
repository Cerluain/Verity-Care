"""Facility dashboard API (build plan Phase 3).

The facility enters its own residents, medication orders and invoices here. The Investigator
medicine tiles (medicines.py) read the same tables, so a change here shows there on refresh.

Everything stored here is SYNTHETIC demo data: residents have generated IDs only (no names, no PHI);
invoices are illustrative (loaded from data/demo/havasu/*.json or typed in by hand) and flagged demo.

  GET    /facility/api/facilities                      facilities with demo data (care.db) + others
  GET    /facility/api/medicines                       medicine catalog (real NDCs, nadac.py)
  GET    /facility/api/{fid}/residents                 residents + active orders
  POST   /facility/api/{fid}/residents                 add a demo resident (ID generated)
  DELETE /facility/api/residents/{rid}                 remove a resident + orders (story residents protected)
  POST   /facility/api/orders                          add a medication order
  DELETE /facility/api/orders/{oid}                    stop (remove) an order
  GET    /facility/api/{fid}/invoices                  invoices + lines + totals
  GET    /facility/api/{fid}/demo-invoices             demo invoice files and whether loaded
  POST   /facility/api/{fid}/invoices/load-demo        load one demo invoice file (idempotent)
  POST   /facility/api/{fid}/invoices                  enter an invoice by hand
  DELETE /facility/api/invoices/{iid}                  remove an invoice
  POST   /facility/api/invoices/{iid}/anchor           optional photo -> IPFS, sign + record on-chain
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime

import httpx
import base64

from fastapi import APIRouter, HTTPException, Request

import care_db
import nadac
from care_db import _lock

router = APIRouter(prefix="/facility/api")
ONCHAIN = os.getenv("ONCHAIN_SERVICE_URL", "http://localhost:8001")
FACILITIES_JSON = care_db.REPO_ROOT / "data" / "facilities.json"

# Months we have NADAC prices for in the 2026 file (effective Sep 23, Oct 21, Nov 18 2026 cover these).
INVOICE_PERIODS = ["2026-09", "2026-10", "2026-11", "2026-12"]
DEFAULT_TIMES = {1: ["08:00"], 2: ["08:00", "20:00"], 3: ["07:45", "12:15", "17:15"],
                 4: ["08:00", "12:00", "16:00", "20:00"]}

def db():
    return care_db.get()


def _fac(fid: str) -> dict:
    r = db().execute("SELECT * FROM az_facilities WHERE id=?", (fid,)).fetchone()
    if not r:
        raise HTTPException(404, f"no demo data for {fid} yet")
    return dict(r)


def _med(mid: str) -> dict:
    if mid not in nadac.MEDICINES:
        raise HTTPException(400, f"unknown medicine {mid}")
    return nadac.MEDICINES[mid]


# --------------------------------------------------------------------------- catalog
@router.get("/facilities")
def facilities():
    have = {r["id"]: dict(r) for r in db().execute("SELECT * FROM az_facilities")}
    out = [{**f, "has_demo_data": True} for f in have.values()]
    try:
        for f in json.loads(FACILITIES_JSON.read_text()):
            if f["id"] not in have and (f.get("state") == "AZ" or f["id"].endswith("-az")):
                out.append({"id": f["id"], "name": f["name"], "city": f.get("city"), "state": f.get("state", "AZ"),
                            "has_demo_data": False})
    except Exception:
        pass
    return out


@router.get("/medicines")
def medicines():
    return [{"id": mid, "name": m["name"], "strength": m["strength"], "pack": m["pack"],
             "pack_unit": m["pack_unit"], "dose_unit": m["dose_unit"], "kind": m["kind"],
             "ndc": m["ndc"], "ndc_display": nadac.ndc_display(m["ndc"])}
            for mid, m in nadac.MEDICINES.items()]


# --------------------------------------------------------------------------- residents + orders
def _order_out(o) -> dict:
    m = nadac.MEDICINES.get(o["medicine_id"], {})
    return {"id": o["id"], "medicine_id": o["medicine_id"], "medicine": f"{m.get('name')} {m.get('strength')}",
            "dose": o["dose"], "doses_per_day": o["doses_per_day"], "times": json.loads(o["times"] or "[]"),
            "dose_text": f"{o['dose']:g} {m.get('dose_unit', '')} × {o['doses_per_day']}/day"}


@router.get("/{fid}/residents")
def residents(fid: str):
    fac = _fac(fid)
    rows = db().execute("SELECT * FROM az_residents WHERE facility_id=?", (fid,)).fetchall()
    orders: dict[str, list] = {}
    for o in db().execute("""SELECT o.* FROM az_med_orders o JOIN az_residents r ON r.id=o.resident_id
                             WHERE r.facility_id=? AND o.active=1 ORDER BY o.created_at, o.id""", (fid,)):
        orders.setdefault(o["resident_id"], []).append(_order_out(o))
    out = []
    for r in rows:
        p = json.loads(r["profile_json"] or "{}")
        out.append({"id": r["id"], "display_id": p.get("display_id"), "name": care_db.STORY_NAMES.get(p.get("display_id") or ""),
                    "age": r["age"], "room": r["room"],
                    "admitted": r["admitted"], "story": bool(p.get("story")), "added_here": bool(p.get("added_here")),
                    "orders": orders.get(r["id"], [])})
    out.sort(key=lambda x: int(re.sub(r"\D", "", x["display_id"] or "0") or 0))
    return {"facility": fac, "residents": out, "synthetic": True}


@router.post("/{fid}/residents")
async def add_resident(fid: str, req: Request):
    fac = _fac(fid)
    b = await req.json()
    with _lock:
        nums = [int(m.group(1)) for (pj,) in db().execute(
            "SELECT profile_json FROM az_residents WHERE facility_id=?", (fid,))
                if (m := re.search(r'"display_id": "H-(\d+)"', pj or ""))]
        n = max(nums or [100]) + 1
        rid, disp = f"hav-h-{n}", f"H-{n}"
        profile = {"display_id": disp, "story": False, "therapy": [], "synthetic": True, "added_here": True}
        db().execute("INSERT INTO az_residents VALUES (?,?,?,?,?,?,?,?)",
                     (rid, f"Demo Resident {disp}", int(b.get("age") or 80), str(b.get("room") or "")[:8],
                      fid, fac["name"], b.get("admitted") or datetime.now().date().isoformat(), json.dumps(profile)))
        db().commit()
    return {"id": rid, "display_id": disp}


@router.delete("/residents/{rid}")
def delete_resident(rid: str):
    r = db().execute("SELECT profile_json FROM az_residents WHERE id=?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "no such resident")
    if json.loads(r["profile_json"] or "{}").get("story"):
        raise HTTPException(409, "this resident is used in the Guardian demo and can't be removed")
    with _lock:
        db().execute("DELETE FROM az_med_orders WHERE resident_id=?", (rid,))
        db().execute("DELETE FROM az_residents WHERE id=?", (rid,))
        db().commit()
    return {"ok": True}


@router.post("/orders")
async def add_order(req: Request):
    b = await req.json()
    rid, mid = b.get("resident_id"), b.get("medicine_id")
    _med(mid)
    if not db().execute("SELECT 1 FROM az_residents WHERE id=?", (rid,)).fetchone():
        raise HTTPException(404, "no such resident")
    dose, dpd = float(b.get("dose") or 0), int(b.get("doses_per_day") or 0)
    if dose <= 0 or not 1 <= dpd <= 4:
        raise HTTPException(400, "dose must be > 0 and doses per day 1–4")
    times = b.get("times") or DEFAULT_TIMES[dpd]
    with _lock:
        n = db().execute("SELECT COUNT(*) FROM az_med_orders WHERE resident_id=?", (rid,)).fetchone()[0]
        oid = f"{rid}:{mid}:{n}:{int(datetime.now().timestamp())}"
        db().execute(f"INSERT INTO az_med_orders VALUES (?,?,?,?,?,?,1,{care_db.NOW})",
                     (oid, rid, mid, dose, dpd, json.dumps(times)))
        care_db.sync_med_plan(db(), rid)   # Guardian story residents: medication tasks follow the orders
        db().commit()
    return {"id": oid}


@router.delete("/orders/{oid:path}")
def delete_order(oid: str):
    with _lock:
        row = db().execute("SELECT resident_id FROM az_med_orders WHERE id=?", (oid,)).fetchone()
        cur = db().execute("DELETE FROM az_med_orders WHERE id=?", (oid,))
        if row:
            care_db.sync_med_plan(db(), row["resident_id"])
        db().commit()
    if not cur.rowcount:
        raise HTTPException(404, "no such order")
    return {"ok": True}


# --------------------------------------------------------------------------- invoices
def _invoice_out(iv) -> dict:
    iv = dict(iv)
    lines = []
    for li in db().execute("SELECT * FROM az_invoice_lines WHERE invoice_id=? ORDER BY length(id), id", (iv["id"],)):
        m = nadac.MEDICINES.get(li["medicine_id"], {})
        lines.append({"id": li["id"], "medicine_id": li["medicine_id"], "name": f"{m.get('name')} {m.get('strength')}",
                      "pack": m.get("pack"), "ndc_display": nadac.ndc_display(li["ndc"]), "qty_packs": li["qty_packs"],
                      "unit_price": li["unit_price"], "total": round(li["qty_packs"] * li["unit_price"], 2)})
    iv["lines"] = lines
    iv["total"] = round(sum(l["total"] for l in lines), 2)
    iv["demo"] = bool(iv["demo"])
    return iv


@router.get("/{fid}/invoices")
def invoices(fid: str):
    _fac(fid)
    rows = db().execute("SELECT * FROM az_invoices WHERE facility_id=? ORDER BY period DESC, date DESC", (fid,)).fetchall()
    return {"invoices": [_invoice_out(r) for r in rows], "periods": INVOICE_PERIODS}


@router.get("/{fid}/demo-invoices")
def demo_invoices(fid: str):
    _fac(fid)
    loaded = {r[0] for r in db().execute("SELECT invoice_no FROM az_invoices WHERE facility_id=?", (fid,))}
    out = []
    for p in sorted(care_db.HAVASU_DIR.glob("invoices-*.json")):
        d = json.loads(p.read_text())
        if d.get("facility_id") != fid:
            continue
        out.append({"file": p.name, "period": d["period"], "invoice_no": d["invoice_no"], "date": d["date"],
                    "supplier_label": d["supplier_label"], "lines": len(d["lines"]),
                    "total": d.get("total"), "loaded": d["invoice_no"] in loaded})
    return out


@router.get("/{fid}/demo-invoices/{period}")
def demo_invoice_lines(fid: str, period: str):
    """Line items of one month's demo invoice. The restored Facility page uses this as its "parse" step:
    the line items come from our demo file, not from reading the photo."""
    _fac(fid)
    path = care_db.HAVASU_DIR / f"invoices-{period}.json"
    if not re.fullmatch(r"\d{4}-\d{2}", period) or not path.exists():
        raise HTTPException(404, f"no demo invoice for {period}")
    d = json.loads(path.read_text())
    if d.get("facility_id") != fid:
        raise HTTPException(404, f"no demo invoice for {period}")
    lines = []
    for li in d["lines"]:
        m = nadac.MEDICINES.get(li["medicine_id"], {})
        lines.append({"medicine_id": li["medicine_id"], "name": f"{m.get('name')} {m.get('strength')}", "pack": m.get("pack"),
                      "ndc_display": nadac.ndc_display(li["ndc"]), "qty_packs": li["qty_packs"], "unit_price": li["unit_price"]})
    return {"period": d["period"], "invoice_no": d["invoice_no"], "date": d["date"],
            "supplier_label": d["supplier_label"], "lines": lines, "source": "demo-file"}


@router.post("/{fid}/invoices/upload")
async def upload_invoice(fid: str, req: Request):
    """Restored Facility page: save the (edited) invoice lines with its photo, then sign and record it on-chain.
    JSON {period, invoice_no, supplier_label, date?, lines:[{medicine_id, qty_packs, unit_price}], photo_b64?, filename?, mime?, signer?}.
    An invoice with the same number is replaced, so uploading a month twice never double-counts."""
    _fac(fid)
    b = await req.json()
    period = b.get("period")
    if period not in INVOICE_PERIODS:
        raise HTTPException(400, f"period must be one of {INVOICE_PERIODS} (months with NADAC prices)")
    supplier, inv_no = (b.get("supplier_label") or "").strip(), (b.get("invoice_no") or "").strip()
    if not supplier or not inv_no:
        raise HTTPException(400, "supplier and invoice number are required")
    lines = []
    for li in b.get("lines") or []:
        m = _med(li.get("medicine_id"))
        q, u = float(li.get("qty_packs") or 0), float(li.get("unit_price") or 0)
        if q <= 0 or u < 0:
            continue
        lines.append((li["medicine_id"], m["ndc"], q, u))
    if not lines:
        raise HTTPException(400, "add at least one line with a quantity")
    iid = "inv-" + re.sub(r"[^a-z0-9]+", "-", inv_no.lower()).strip("-")
    with _lock:
        for (old,) in db().execute("SELECT id FROM az_invoices WHERE facility_id=? AND (invoice_no=? OR id=?)",
                                   (fid, inv_no, iid)).fetchall():
            db().execute("DELETE FROM az_invoice_lines WHERE invoice_id=?", (old,))
            db().execute("DELETE FROM az_invoices WHERE id=?", (old,))
        db().execute(f"""INSERT INTO az_invoices (id, facility_id, supplier_label, invoice_no, date, period, demo,
                        source, note, created_at) VALUES (?,?,?,?,?,?,1,'upload',?,{care_db.NOW})""",
                     (iid, fid, supplier, inv_no, b.get("date") or f"{period}-28", period,
                      "Uploaded in the Facility dashboard. Line items come from the demo invoice file (illustrative), checked by the operator."))
        for n, (mid, ndc, q, u) in enumerate(lines):
            db().execute("INSERT INTO az_invoice_lines VALUES (?,?,?,?,?,?)", (f"{iid}-{n}", iid, mid, ndc, q, u))
        db().commit()
    return await _anchor(iid, b)


@router.post("/{fid}/invoices/load-demo")
async def load_demo(fid: str, req: Request):
    _fac(fid)
    period = (await req.json()).get("period")
    path = care_db.HAVASU_DIR / f"invoices-{period}.json"
    if not re.fullmatch(r"\d{4}-\d{2}", period or "") or not path.exists():
        raise HTTPException(404, f"no demo invoice for {period}")
    with _lock:
        iid = care_db.load_invoice_file(db(), path, source="demo-file")
        db().commit()
    return _invoice_out(db().execute("SELECT * FROM az_invoices WHERE id=?", (iid,)).fetchone())


@router.post("/{fid}/invoices")
async def enter_invoice(fid: str, req: Request):
    _fac(fid)
    b = await req.json()
    period = b.get("period")
    if period not in INVOICE_PERIODS:
        raise HTTPException(400, f"period must be one of {INVOICE_PERIODS} (months with NADAC prices)")
    supplier = (b.get("supplier_label") or "").strip()
    inv_no = (b.get("invoice_no") or "").strip()
    if not supplier or not inv_no:
        raise HTTPException(400, "supplier and invoice number are required")
    lines = []
    for li in b.get("lines") or []:
        m = _med(li.get("medicine_id"))
        q, u = float(li.get("qty_packs") or 0), float(li.get("unit_price") or 0)
        if q <= 0 or u < 0:
            raise HTTPException(400, "each line needs qty > 0 and a price")
        lines.append((li["medicine_id"], m["ndc"], q, u))
    if not lines:
        raise HTTPException(400, "add at least one line")
    iid = "inv-m-" + re.sub(r"[^a-z0-9]+", "-", inv_no.lower()).strip("-")
    with _lock:
        if db().execute("SELECT 1 FROM az_invoices WHERE id=?", (iid,)).fetchone():
            raise HTTPException(409, f"invoice {inv_no} already exists")
        db().execute(f"""INSERT INTO az_invoices (id, facility_id, supplier_label, invoice_no, date, period, demo,
                        source, note, created_at) VALUES (?,?,?,?,?,?,1,'manual',?,{care_db.NOW})""",
                     (iid, fid, supplier, inv_no, b.get("date") or f"{period}-28", period,
                      "Entered by hand on the Staff page (illustrative)"))
        for n, (mid, ndc, q, u) in enumerate(lines):
            db().execute("INSERT INTO az_invoice_lines VALUES (?,?,?,?,?,?)", (f"{iid}-{n}", iid, mid, ndc, q, u))
        db().commit()
    return _invoice_out(db().execute("SELECT * FROM az_invoices WHERE id=?", (iid,)).fetchone())


@router.delete("/invoices/{iid}")
def delete_invoice(iid: str):
    with _lock:
        db().execute("DELETE FROM az_invoice_lines WHERE invoice_id=?", (iid,))
        cur = db().execute("DELETE FROM az_invoices WHERE id=?", (iid,))
        db().commit()
    if not cur.rowcount:
        raise HTTPException(404, "no such invoice")
    return {"ok": True}


@router.post("/invoices/{iid}/anchor")
async def anchor_invoice(iid: str, req: Request):
    """JSON {photo_b64?, filename?, mime?, signer?}. Optional invoice photo -> IPFS (onchain /pin/file), then the existing facility-signed
    inventory commit (claim type 6) with the invoice lines. Saves tx hash back on the invoice."""
    return await _anchor(iid, await req.json() if (await req.body()) else {})


async def _anchor(iid: str, b: dict) -> dict:
    row = db().execute("SELECT * FROM az_invoices WHERE id=?", (iid,)).fetchone()
    if not row:
        raise HTTPException(404, "no such invoice")
    iv = _invoice_out(row)
    signer = b.get("signer") or "FACILITY-ADMIN"
    pin = {"cid": "", "sha256": "", "mime": "", "pin_mode": "none"}
    async with httpx.AsyncClient(timeout=60.0) as c:
        if b.get("photo_b64"):  # JSON body: the dashboard venv has no python-multipart
            raw = base64.b64decode(b["photo_b64"].split(",")[-1])
            if len(raw) > 10_000_000:
                raise HTTPException(413, "photo too large (10 MB max)")
            r = await c.post(f"{ONCHAIN}/pin/file",
                             files={"file": (b.get("filename") or "invoice.jpg", raw, b.get("mime") or "image/jpeg")})
            if r.status_code != 200:
                raise HTTPException(502, f"photo pin failed: {r.text[:200]}")
            pin = r.json()
        body = {"facility_id": iv["facility_id"], "period": iv["period"], "staff_pseudonym": signer,
                "invoice_ref": iv["invoice_no"], "supplier": iv["supplier_label"],
                "line_items": [{"drug": f"{l['name']} ({l['ndc_display']})", "qty": l["qty_packs"],
                                "unit_price": l["unit_price"], "total": l["total"]} for l in iv["lines"]],
                "receipt_total": iv["total"], "image_cid": pin["cid"], "image_sha256": pin["sha256"],
                "image_mime": pin["mime"] or "image/jpeg", "source": "facility-dashboard"}
        try:
            r = await c.post(f"{ONCHAIN}/facility/inventory/commit", json=body)
        except httpx.HTTPError as e:
            raise HTTPException(503, f"on-chain service not reachable: {e}")
    if r.status_code != 200:
        raise HTTPException(502, f"on-chain commit failed: {r.text[:200]}")
    res = r.json()
    with _lock:
        db().execute("UPDATE az_invoices SET tx_hash=?, explorer_url=?, photo_cid=?, photo_sha256=? WHERE id=?",
                     (res.get("tx_hash"), res.get("explorer_url"), pin["cid"] or None, pin["sha256"] or None, iid))
        db().commit()
    return {**_invoice_out(db().execute("SELECT * FROM az_invoices WHERE id=?", (iid,)).fetchone()),
            "commit": {k: res.get(k) for k in ("tx_hash", "explorer_url", "block_number", "claim_hash",
                                               "metadata_url", "image_url", "pin_mode", "mocked")},
            "photo_pin_mode": pin.get("pin_mode")}
