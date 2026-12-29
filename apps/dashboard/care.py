"""Guardian timeline + staff check-in API (Dev A). Storage: Postgres (care_db.py).

Staff check-in (POST /care/events):
  photo → apps/onchain POST /delivery (Saswata's Proof-of-Service pipeline):
  image → IPFS, metadata → IPFS, sha256(canonical(metadata)) committed on-chain
  (claim_type 5, STAFF wallet). We store tx/CIDs against the care-plan item so the
  guardian timeline shows it. If the onchain service is down (or older, without
  /delivery), we fall back to /commit claim_type 1, then to "recorded, not anchored".

Disputes (POST /care/disputes) are ROUTED, not sent straight to the state:
  1. facility (Director of Nursing)            — always
  2. State Long-Term Care Ombudsman            — if a safety item (medication)
  3. State investigator (MFCU)                  — only if the item is BILLED, or the
                                                 family has disputed 2+ items in 7 days
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

import care_db
from care_db import _lock, PHOTOS_DIR as PHOTOS

ONCHAIN_SERVICE_URL = os.getenv("ONCHAIN_SERVICE_URL", "http://localhost:8001")
CARE_DEMO_TIME = os.getenv("CARE_DEMO_TIME", "")   # empty -> real local time (on-time demo); "HH:MM" to pin
SERVICE_TYPE = {"meal": "meal", "medication": "medication", "therapy": "pt_session",
                "vitals": "visit", "activity": "visit"}
ROLE_LABEL = {"RN": "Registered nurse", "LPN": "Licensed practical nurse", "CNA": "Nursing aide",
              "PT": "Physical therapist", "OT": "Occupational therapist"}

router = APIRouter()
_http = httpx.Client(timeout=90.0)
CMS_CACHE = care_db.REPO_ROOT / "data" / "cms-cache"

# Fixed reasons a family can pick (contexts/11 §6, decision D6). No free text.
DISPUTE_REASONS = [
    "Did not happen",
    "Happened at a different time",
    "Different staff member than shown",
    "Wrong item / wrong dose",
    "Incomplete (started but not finished)",
    "Billed but resident was not in the facility",
]

# Fixed replies the facility (nurse or Director of Nursing) can give to a family report.
DISPUTE_RESPONSES = [
    "Confirmed: it was missed",
    "It happened: check-in on record",
    "Happened at a different time",
    "Under review by the Director of Nursing",
]


def db():
    return care_db.get()


def _strip_jpeg_metadata(raw: bytes) -> bytes:
    """Drop EXIF/GPS (APP1..APP15) and comment segments from a JPEG; keep image data.
    Non-JPEG input is returned unchanged (the staff page always sends a canvas JPEG)."""
    if raw[:2] != b"\xff\xd8":
        return raw
    out, i = bytearray(b"\xff\xd8"), 2
    while i + 4 <= len(raw) and raw[i] == 0xFF:
        marker = raw[i + 1]
        if marker == 0xDA:                      # start of scan: copy the rest as-is
            out += raw[i:]
            return bytes(out)
        seg_len = int.from_bytes(raw[i + 2:i + 4], "big")
        if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
            out += raw[i:i + 2 + seg_len]
        i += 2 + seg_len
    return bytes(out) + raw[i:]


def _today() -> str:
    return date.today().isoformat()


def _now_hhmm() -> str:
    return CARE_DEMO_TIME or datetime.now().strftime("%H:%M")


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(r) -> dict:
    return dict(r) if r else None


def _resident(rid: str) -> dict:
    r = _row(db().execute("SELECT * FROM az_residents WHERE id=?", (rid,)).fetchone())
    if not r:
        raise HTTPException(404, f"unknown resident {rid}")
    r["profile"] = json.loads(r.pop("profile_json"))
    r["number"] = r["profile"].get("display_id") or r["name"]
    r["display_id"] = care_db.label(r["number"])
    r["guardian"] = _row(db().execute("SELECT * FROM az_guardians WHERE resident_id=?", (rid,)).fetchone())
    return r


# Per-category windows (minutes). Tighter for anything safety-critical, looser for
# optional activities. See contexts/saswata.md "decisions log" (Nov 22) for rationale.
# NOTE: medication is the tightest because insulin timing matters clinically.
CATEGORY_WINDOW = {
    "medication": (10, 10),   # ±10 min (insulin, scheduled meds)
    "vitals":     (20, 30),   # morning rounds, slight slack
    "meal":       (20, 20),   # breakfast tight; tray delivery + eating pace
    "therapy":    (60, 120),  # PT/OT reschedules intraday
    "activity":   (60, 180),  # optional, loose
}
CATEGORY_WINDOW_DEFAULT = (30, 60)


def _hhmm_from_iso(iso: str) -> str | None:
    """Extract local HH:MM from an ISO-like timestamp. Handles both UTC-Z and offset forms."""
    if not iso:
        return None
    try:
        # Python 3.11+ fromisoformat handles the 'Z' suffix fine.
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        # Convert to local wallclock so it compares apples-to-apples with scheduled HH:MM.
        local = dt.astimezone()
        return local.strftime("%H:%M")
    except Exception:
        m = re.search(r"T(\d{2}):(\d{2})", iso) or re.search(r"(\d{2}):(\d{2})", iso)
        return f"{m.group(1)}:{m.group(2)}" if m else None


def _12h(hhmm: str | None) -> str:
    """'07:30' -> '7:30 AM' for display text."""
    if not hhmm or not re.match(r"^\d{1,2}:\d{2}$", hhmm):
        return hhmm or ""
    h, m = int(hhmm.split(":")[0]), hhmm.split(":")[1]
    return f"{(h % 12) or 12}:{m} {'AM' if h < 12 else 'PM'}"


def _mins_between(hhmm_a: str, hhmm_b: str) -> int:
    """Signed minutes from a→b (negative = a is after b)."""
    ah, am = int(hhmm_a[:2]), int(hhmm_a[-2:])
    bh, bm = int(hhmm_b[:2]), int(hhmm_b[-2:])
    return (bh * 60 + bm) - (ah * 60 + am)


def _classify(scheduled_hhmm: str, now_hhmm: str, captured_hhmm: str | None,
              category: str, day: str, today: str) -> str:
    """Return status for a plan item under the window policy.
    verified         → photo landed inside [scheduled-before, scheduled+after]
    verified_late    → photo landed AFTER the window
    upcoming         → clock hasn't reached scheduled-before yet (today only)
    due              → clock is inside the window, no photo yet (today only)
    delayed          → clock is past scheduled+after, no photo (today only, or any past day)
    """
    before, after = CATEGORY_WINDOW.get(category, CATEGORY_WINDOW_DEFAULT)
    if captured_hhmm:
        delta = _mins_between(scheduled_hhmm, captured_hhmm)   # positive = captured AFTER scheduled
        return "verified_late" if delta > after else "verified"
    # No photo yet.
    if day < today:
        return "delayed"
    pre_start = _mins_between(now_hhmm, scheduled_hhmm)        # positive = scheduled is in the future
    if pre_start > before:
        return "upcoming"
    past_end = _mins_between(scheduled_hhmm, now_hhmm) - after # positive = past the window end
    if past_end > 0:
        return "delayed"
    return "due"


def _items(rid: str, day: str) -> list[dict]:
    plan = [dict(x) for x in db().execute("SELECT * FROM az_care_plan WHERE resident_id=? ORDER BY time", (rid,))]
    ins = {x["plan_item_id"]: dict(x) for x in db().execute(
        "SELECT * FROM az_check_ins WHERE resident_id=? AND day=? ORDER BY captured_at", (rid, day))}
    dsp = {x["plan_item_id"]: dict(x) for x in db().execute(
        "SELECT * FROM az_disputes WHERE resident_id=? AND day=?", (rid, day))}
    staff = {x["id"]: dict(x) for x in db().execute("SELECT * FROM az_staff")}
    now, today = _now_hhmm(), _today()
    out = []
    for p in plan:
        ev, d = ins.get(p["id"]), dsp.get(p["id"])
        if d:
            d["route"] = json.loads(d.pop("route_json"))
        captured = _hhmm_from_iso(ev.get("captured_at") or "") if ev else None
        if d:
            status = "disputed"
        else:
            status = _classify(p["time"], now, captured, p["category"], day, today)
        if ev and ev.get("staff_id") in staff:
            ev["staff"] = staff[ev["staff_id"]]
        before, after = CATEGORY_WINDOW.get(p["category"], CATEGORY_WINDOW_DEFAULT)
        out.append({**p, "status": status, "event": ev, "dispute": d,
                    "window": {"before_min": before, "after_min": after}})
    return out


# ------------------------------------------------------------------ guardian side
def _number(row) -> str:
    try:
        return json.loads(row["profile_json"] or "{}").get("display_id") or row["name"]
    except Exception:
        return row["name"]


def _display(row) -> str:
    """Synthetic name for story residents (e.g. 'Rosa D.'), else the H-number."""
    return care_db.label(_number(row))


def _cms_facts(fid: str) -> dict | None:
    """Real CMS facts for the Guardian header strip (cached CMS Provider Data Catalog pull)."""
    f = db().execute("SELECT ccn FROM az_facilities WHERE id=?", (fid,)).fetchone()
    p = CMS_CACHE / f"{f['ccn']}.json" if f and f["ccn"] else None
    if not p or not p.exists():
        return None
    c = json.loads(p.read_text())
    pr = c.get("profile") or {}
    cit = c.get("citations") or []
    last = max((x.get("survey_date") or "" for x in cit), default="")
    org = next((o["owner_name"] for o in c.get("owners", []) if o.get("owner_type") == "Organization"
                and "DIRECT" in (o.get("role_played_by_owner_or_manager_in_facility") or "")), None)
    src = c.get("sources", {})
    return {"ccn": c.get("ccn"), "overall_rating": pr.get("overall_rating"),
            "health_inspection_rating": pr.get("health_inspection_rating"),
            "beds": pr.get("number_of_certified_beds"),
            "avg_residents_per_day": pr.get("average_number_of_residents_per_day"),
            "fines": int(float(pr.get("number_of_fines") or 0)),
            "fines_total": float(pr.get("total_amount_of_fines_in_dollars") or 0),
            "citations": len(cit), "last_inspection": last or None,
            "owner": org.title() if org else None, "chain": (pr.get("chain_name") or "").title() or None,
            "processing_date": pr.get("processing_date"), "fetched_at": c.get("fetched_at"),
            "source": "CMS Provider Data Catalog (Provider Information, Ownership, Penalties, Health Deficiencies)",
            "source_url": src.get("profile", {}).get("dataset_url"),
            "care_compare_url": f"https://www.medicare.gov/care-compare/details/nursing-home/{c.get('ccn')}"}


@router.get("/care/facilities")
def care_facilities():
    """Facilities with Guardian / Staff demo data (care plans), with real CMS facts."""
    out = []
    for f in db().execute("SELECT * FROM az_facilities ORDER BY name"):
        n = db().execute("""SELECT COUNT(DISTINCT r.id) FROM az_residents r JOIN az_guardians g ON g.resident_id=r.id
                            WHERE r.facility_id=?""", (f["id"],)).fetchone()[0]
        out.append({**dict(f), "family_accounts": n, "cms": _cms_facts(f["id"])})
    return {"facilities": out, "default": care_db.FACILITY_ID}


@router.get("/care/dispute-reasons")
def dispute_reasons():
    return {"reasons": DISPUTE_REASONS}


@router.get("/care/residents")
def residents(facility_id: str | None = None):
    """Residents with a family account (Guardian story residents) at one facility."""
    fid = facility_id or care_db.FACILITY_ID
    rows = []
    for x in db().execute("""SELECT r.id, r.name, r.age, r.room, r.profile_json FROM az_residents r
                             JOIN az_guardians g ON g.resident_id=r.id WHERE r.facility_id=? ORDER BY r.id""", (fid,)):
        rows.append({"id": x["id"], "name": x["name"], "display_id": _display(x), "number": _number(x), "age": x["age"], "room": x["room"]})
    f = db().execute("SELECT name FROM az_facilities WHERE id=?", (fid,)).fetchone()
    return {"residents": rows, "facility_id": fid, "facility": f["name"] if f else fid,
            "cms": _cms_facts(fid), "synthetic": True}


@router.get("/care/residents/{rid}")
def resident_profile(rid: str):
    r = _resident(rid)
    r["history"] = [dict(x) for x in db().execute(
        "SELECT day, kind, title, detail FROM az_history WHERE resident_id=? ORDER BY day DESC", (rid,))]
    adm = date.fromisoformat(r["admitted"])
    r["days_in_care"] = (date.today() - adm).days
    # Medications come from the same med_orders the Facility dashboard edits and the Investigator counts.
    import nadac
    meds = []
    for o in db().execute("SELECT * FROM az_med_orders WHERE resident_id=? AND active=1 ORDER BY created_at, id", (rid,)):
        m = nadac.MEDICINES.get(o["medicine_id"], {})
        meds.append({"name": f"{m.get('name')} {m.get('strength')}",
                     "dose": f"{o['dose']:g} {m.get('dose_unit', '')}" + ("" if o["doses_per_day"] == 1 else f" × {o['doses_per_day']}/day"),
                     "when": ", ".join(_12h(t) for t in json.loads(o["times"] or "[]")),
                     "ndc": nadac.ndc_display(m["ndc"]) if m else None})
    r["profile"]["meds"] = meds
    return r


@router.get("/care/days")
def days():
    go_live = care_db.GO_LIVE().isoformat()
    return {"go_live": go_live, "today": _today(),
            "days": [{"day": d, "before_go_live": d < go_live} for d in care_db.days_back(7)]}


@router.get("/care/timeline/{rid}")
def timeline(rid: str, day: str | None = None):
    r = _resident(rid)
    day = day or _today()
    go_live = care_db.GO_LIVE().isoformat()
    if day < go_live:
        return {"resident": r, "day": day, "before_go_live": True, "go_live": go_live,
                "demo_time": _now_hhmm(), "counts": {}, "items": []}
    items = _items(rid, day)
    counts = {s: sum(i["status"] == s for i in items)
              for s in ("verified", "verified_late", "due", "delayed", "disputed", "upcoming")}
    return {"resident": r, "day": day, "before_go_live": False, "go_live": go_live,
            "demo_time": _now_hhmm(), "counts": counts, "items": items}


def _route(item: dict, rid: str, pid: str, now: str, prior: int) -> tuple[list, str]:
    """Where a family report goes: facility always; ombudsman now for medication, else after 24 h;
    state investigator when the service is billed or the family has reported repeatedly."""
    route = [{"to": "facility", "label": "Sent to the facility (Director of Nursing)", "at": now, "done": True}]
    if item["category"] == "medication":
        route.append({"to": "ombudsman", "label": "Escalated to the State Long-Term Care Ombudsman (missed medication is a safety issue)", "at": now, "done": True})
    else:
        route.append({"to": "ombudsman", "label": "Goes to the State Long-Term Care Ombudsman if not resolved in 24 h", "at": None, "done": False})
    why = []
    if item["billed"]:
        why.append(f"this service is billed ({item['billed']})")
    if prior >= 1:
        why.append(f"{prior + 1} disputes from this family in 7 days")
    if why:
        route.append({"to": "investigator", "label": "Referred to the state investigator (MFCU): " + "; ".join(why), "at": now, "done": True})
    status = route[-1]["to"] if route[-1]["done"] else "facility"
    return route, status


def _save_dispute(rid: str, pid: str, day: str, reason: str, created_at: str, **extra) -> dict:
    item = _row(db().execute("SELECT * FROM az_care_plan WHERE id=? AND resident_id=?", (pid, rid)).fetchone())
    if not item:
        raise HTTPException(400, "unknown plan_item_id")
    since = (date.today() - timedelta(days=7)).isoformat()
    prior = db().execute("SELECT COUNT(*) FROM az_disputes WHERE resident_id=? AND day>=? AND plan_item_id<>?",
                         (rid, since, pid)).fetchone()[0]
    route, status = _route(item, rid, pid, created_at, prior)
    g = db().execute("SELECT name, relation FROM az_guardians WHERE resident_id=?", (rid,)).fetchone()
    row = {"id": "dsp-" + uuid.uuid4().hex[:8], "plan_item_id": pid, "resident_id": rid, "day": day,
           "reason": reason, "created_at": created_at, "route_json": json.dumps(route), "status": status,
           "guardian": f"{g['name']} ({g['relation']})" if g else None, **extra}
    db().execute("DELETE FROM az_disputes WHERE resident_id=? AND plan_item_id=? AND day=?", (rid, pid, day))
    db().execute(f"INSERT INTO az_disputes ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    return {"id": row["id"], "route": route, "status": status}


@router.post("/care/disputes")
async def dispute(req: Request):
    b = await req.json()
    rid, pid = b.get("resident_id", ""), b.get("plan_item_id", "")
    reason = b.get("reason")
    if reason not in DISPUTE_REASONS:
        raise HTTPException(400, "reason must be one of the fixed reasons (GET /care/dispute-reasons)")
    _resident(rid)
    with _lock:
        out = _save_dispute(rid, pid, b.get("day") or _today(), reason, _utc())
        db().commit()
    return out


@router.get("/care/disputes")
def list_disputes(facility_id: str | None = None, resident_id: str | None = None):
    """Every family report, newest first, with the facility's reply. Used by the Staff page's
    Disputed tab and the Guardian page's "Your reports"."""
    q = """SELECT d.*, r.name AS resident_name, r.profile_json, r.room, p.time, p.title, p.detail, p.category,
                  p.billed, p.owner FROM az_disputes d JOIN az_residents r ON r.id=d.resident_id
           JOIN az_care_plan p ON p.id=d.plan_item_id WHERE 1=1"""
    args: list = []
    if facility_id:
        q += " AND r.facility_id=?"; args.append(facility_id)
    if resident_id:
        q += " AND d.resident_id=?"; args.append(resident_id)
    staff = {x["id"]: dict(x) for x in db().execute("SELECT * FROM az_staff")}
    out = []
    for d in db().execute(q + " ORDER BY d.created_at DESC", args):
        d = dict(d)
        row = {"name": d["resident_name"], "profile_json": d["profile_json"]}
        out.append({
            "id": d["id"], "resident_id": d["resident_id"], "resident": _display(row), "number": _number(row),
            "room": d["room"], "day": d["day"], "time": _12h(d["time"]), "title": d["title"], "detail": d["detail"],
            "category": d["category"], "billed": d["billed"], "reason": d["reason"], "guardian": d["guardian"],
            "created_at": d["created_at"], "route": json.loads(d["route_json"]), "status": d["status"],
            "owner": (staff.get(d["owner"]) or {}).get("name"),
            "response": d["response"], "response_note": d["response_note"],
            "responded_by": (staff.get(d["responded_by"]) or {}).get("name", d["responded_by"]),
            "responded_at": d["responded_at"]})
    return {"disputes": out, "responses": DISPUTE_RESPONSES, "demo": True}


@router.post("/care/disputes/{did}/respond")
async def respond_dispute(did: str, req: Request):
    b = await req.json()
    resp = b.get("response")
    if resp not in DISPUTE_RESPONSES:
        raise HTTPException(400, "response must be one of the fixed replies")
    note = (b.get("note") or "").strip()[:280] or None
    sid = (b.get("staff_id") or "").upper() or None
    with _lock:
        n = db().execute("UPDATE az_disputes SET response=?, response_note=?, responded_by=?, responded_at=? WHERE id=?",
                         (resp, note, sid, _utc(), did)).rowcount
        db().commit()
    if not n:
        raise HTTPException(404, "dispute not found")
    return {"ok": True}


# ------------------------------------------------------------------ shared demo selection
# Links the staff app and the guardian page across devices: when a staff member signs in
# (or opens a resident) on the phone, the guardian page on the laptop follows.
_session: dict = {"staff_id": None, "resident_id": None}


@router.get("/care/session")
def get_session():
    out = dict(_session)
    if out["staff_id"]:
        s = _row(db().execute("SELECT id, name, role FROM az_staff WHERE id=?", (out["staff_id"],)).fetchone())
        out["staff"] = s
        out["residents"] = [{"id": x["id"], "name": x["name"], "room": x["room"], "display_id": _display(x), "number": _number(x)}
                            for x in db().execute(
            """SELECT r.id, r.name, r.room, r.profile_json FROM az_residents r JOIN az_assignments a ON a.resident_id=r.id
               WHERE a.staff_id=? ORDER BY r.id""", (out["staff_id"],))]
    return out


@router.post("/care/session")
async def set_session(req: Request):
    b = await req.json()
    if "staff_id" in b:
        sid = (b["staff_id"] or "").upper() or None
        if sid and not db().execute("SELECT 1 FROM az_staff WHERE id=?", (sid,)).fetchone():
            raise HTTPException(404, "Staff ID not found")
        if sid != _session["staff_id"]:
            _session["resident_id"] = None
        _session["staff_id"] = sid
    if "resident_id" in b:
        _session["resident_id"] = b["resident_id"] or None
    return get_session()


# ------------------------------------------------------------------ staff side
@router.get("/care/staff")
def staff_list(facility_id: str | None = None):
    """Demo staff sign-ins for one facility (synthetic people)."""
    fid = facility_id or care_db.FACILITY_ID
    rows = [dict(x) for x in db().execute("""SELECT s.id, s.name, s.role FROM az_staff s WHERE s.facility_id=?
                  AND EXISTS (SELECT 1 FROM az_assignments a WHERE a.staff_id=s.id) ORDER BY s.id DESC""", (fid,))]
    for r in rows:
        r["role_label"] = ROLE_LABEL.get(r["role"], r["role"])
    return {"staff": rows, "facility_id": fid}


@router.get("/care/staff/{sid}")
def staff_login(sid: str):
    s = _row(db().execute("SELECT * FROM az_staff WHERE id=?", (sid.strip().upper(),)).fetchone())
    if not s:
        raise HTTPException(404, "Staff ID not found")
    s["role_label"] = ROLE_LABEL.get(s["role"], s["role"])
    res = []
    for r in db().execute("""SELECT r.id, r.name, r.room, r.age, r.profile_json FROM az_residents r
                             JOIN az_assignments a ON a.resident_id=r.id WHERE a.staff_id=? ORDER BY r.room""", (s["id"],)):
        tasks = [i for i in _items(r["id"], _today()) if i["owner"] == s["id"]]
        res.append({"id": r["id"], "name": r["name"], "room": r["room"], "age": r["age"], "display_id": _display(r), "number": _number(r), "open": sum(t["status"] in ("due", "delayed", "not_verified", "upcoming") for t in tasks),
                    "due": sum(t["status"] in ("due", "delayed", "not_verified") for t in tasks), "total": len(tasks)})
    f = db().execute("SELECT name FROM az_facilities WHERE id=?", (s["facility_id"],)).fetchone()
    return {"staff": s, "residents": res, "facility": f["name"] if f else s["facility_id"],
            "facility_id": s["facility_id"], "demo_time": _now_hhmm()}


@router.get("/care/staff/{sid}/tasks/{rid}")
def staff_tasks(sid: str, rid: str):
    s = staff_login(sid)["staff"]
    if not db().execute("SELECT 1 FROM az_assignments WHERE staff_id=? AND resident_id=?", (s["id"], rid)).fetchone():
        raise HTTPException(403, "Not your resident")
    r = _resident(rid)
    return {"resident": {k: r[k] for k in ("id", "name", "display_id", "number", "room", "age")},
            "allergies": r["profile"]["allergies"],
            "tasks": [i for i in _items(rid, _today()) if i["owner"] == s["id"]]}


@router.post("/care/events")
async def capture(req: Request):
    b = await req.json()
    sid, rid, pid = (b.get("staff_id") or "").upper(), b.get("resident_id", ""), b.get("plan_item_id", "")
    s = _row(db().execute("SELECT * FROM az_staff WHERE id=?", (sid,)).fetchone())
    item = _row(db().execute("SELECT * FROM az_care_plan WHERE id=? AND resident_id=?", (pid, rid)).fetchone())
    if not s or not item:
        raise HTTPException(400, "unknown staff, resident or task")
    if not db().execute("SELECT 1 FROM az_assignments WHERE staff_id=? AND resident_id=?", (sid, rid)).fetchone():
        raise HTTPException(403, "Not your resident")
    data_url = b.get("photo") or ""
    if "," not in data_url:
        raise HTTPException(400, "photo must be a data URL")
    raw = base64.b64decode(data_url.split(",", 1)[1])
    if len(raw) > 8_000_000:
        raise HTTPException(413, "photo too large")
    # Privacy: drop EXIF / GPS before anything is hashed, stored or pinned (the staff page
    # already re-encodes through a canvas; this is the server-side backstop).
    raw = _strip_jpeg_metadata(raw)
    fac_id = db().execute("SELECT facility_id FROM az_residents WHERE id=?", (rid,)).fetchone()[0]

    eid = "evt-" + uuid.uuid4().hex[:10]
    PHOTOS.mkdir(parents=True, exist_ok=True)
    (PHOTOS / f"{eid}.jpg").write_bytes(raw)
    delivered_at = _utc()
    rec = {"photo_sha256": hashlib.sha256(raw).hexdigest()}

    # 1) Saswata's Proof-of-Service pipeline: IPFS + staff wallet (claim type 5)
    try:
        r = _http.post(f"{ONCHAIN_SERVICE_URL}/delivery",
                       data={"facility_id": fac_id, "patient_pseudonym": rid,
                             "service_type": SERVICE_TYPE.get(item["category"], "visit"),
                             "service_detail": f"{item['title']}: {item['detail']}", "staff_pseudonym": sid,
                             "delivered_at": delivered_at},
                       files={"image": (f"{eid}.jpg", raw, "image/jpeg")})
        if r.status_code == 200:
            d = r.json()
            rec.update({k: d.get(k) for k in ("claim_hash", "tx_hash", "explorer_url", "signer_role", "image_cid",
                                              "metadata_cid", "image_url", "metadata_url", "pin_mode")})
            rec["mocked"] = int(bool(d.get("mocked") or str(d.get("tx_hash", "")).startswith("0xmock")))
    except Exception:
        pass
    # 2) Fallback: plain commit (older onchain service without /delivery)
    if not rec.get("tx_hash"):
        att = {"photo_sha256": rec["photo_sha256"], "resident_id": rid, "plan_item_id": pid,
               "staff_id": sid, "captured_at": delivered_at}
        rec["claim_hash"] = "0x" + hashlib.sha256(json.dumps(att, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            r = _http.post(f"{ONCHAIN_SERVICE_URL}/commit", json={"claim_type": 1, "claim_hash": rec["claim_hash"]})
            if r.status_code == 200:
                d = r.json()
                rec.update({"tx_hash": d.get("tx_hash"), "explorer_url": d.get("explorer_url"),
                            "signer_role": d.get("signer_role"), "mocked": int(bool(d.get("mocked")))})
        except Exception:
            pass  # recorded, not anchored

    row = {"id": eid, "plan_item_id": pid, "resident_id": rid, "staff_id": sid, "day": _today(),
           "captured_at": delivered_at, "note": (b.get("note") or None), "seeded": 0,
           "photo_url": f"/care/photos/{eid}", **{k: rec.get(k) for k in (
               "photo_sha256", "claim_hash", "tx_hash", "explorer_url", "signer_role", "mocked", "image_cid",
               "metadata_cid", "image_url", "metadata_url", "pin_mode")}}
    with _lock:
        db().execute(f"INSERT INTO az_check_ins ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        db().commit()
    return row


@router.get("/care/photos/{eid}")
def photo(eid: str):
    p = PHOTOS / f"{eid}.jpg"
    if not eid.startswith("evt-") or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/jpeg")


# ------------------------------------------------------------------ investigator side
@router.get("/care/reports")
def reports(facility_id: str):
    """Investigator-facing stream:
       - family disputes that were routed to the investigator (billed or repeated)
       - DELAYED or VERIFIED_LATE items, especially when the plan item is billed
    Both shapes land in the investigator's GUARDIAN REPORTS tab.
    """
    out = []
    # 1. disputes
    for d in db().execute("""SELECT d.*, r.name AS resident, r.profile_json, p.time, p.title, p.billed FROM az_disputes d
                             JOIN az_residents r ON r.id=d.resident_id JOIN az_care_plan p ON p.id=d.plan_item_id
                             WHERE r.facility_id=? ORDER BY d.created_at DESC""", (facility_id,)):
        d = dict(d)
        route = json.loads(d["route_json"])
        inv = next((s for s in route if s["to"] == "investigator"), None)
        if inv:
            out.append({"id": d["id"], "kind": "dispute", "resident": _display(d), "time": _12h(d["time"]),
                        "title": d["title"], "detail": f'Family: "{d["reason"]}" · {inv["label"]}', "demo": True})

    # 2. delayed / verified_late (today only — past days accumulate too much noise)
    today = _today()
    residents = [{"id": x["id"], "name": _display(x)} for x in db().execute(
        """SELECT r.id, r.name, r.profile_json FROM az_residents r WHERE r.facility_id=?
           AND EXISTS (SELECT 1 FROM az_care_plan p WHERE p.resident_id=r.id)""", (facility_id,))]
    for r in residents:
        for i in _items(r["id"], today):
            if i["status"] in ("delayed", "verified_late"):
                if i["status"] == "delayed":
                    detail = f'Scheduled {_12h(i["time"])}, past ±{i["window"]["after_min"]}-min window, no staff photo.'
                else:
                    cap = _hhmm_from_iso((i["event"] or {}).get("captured_at", "")) or "??:??"
                    detail = f'Scheduled {_12h(i["time"])}, staff photo captured {_12h(cap)} ({i["window"]["after_min"]}+ min late).'
                if i.get("billed"):
                    detail += f' Billed as {i["billed"]}.'
                out.append({"id": f'late-{r["id"]}-{i["id"]}', "kind": i["status"],
                            "resident": r["name"], "time": _12h(i["time"]), "title": i["title"],
                            "detail": detail, "demo": True})
    return {"reports": out, "demo": True,
            "note": "Demo data: synthetic residents and care events at a real facility; not a finding about the facility."}


@router.post("/care/reset")
def reset():
    _session.update({"staff_id": None, "resident_id": None})
    care_db.reset()
    # Also nuke the photo cache so the demo starts with zero uploaded images.
    if PHOTOS.exists():
        for p in PHOTOS.glob("*"):
            try:
                p.unlink()
            except Exception:
                pass
    return {"ok": True, "photos_cleared": True}


# ------------------------------------------------------------------ demo seed
# Demo day for Marcus L. (LPN), who has all three story residents. Tasks keep their real
# clock times (vitals 7:30, breakfast 9:00, lunch 12:00, dinner 5:30 ...). The seed picks the
# round that fits the current time (breakfast before 10:45, lunch until 3:30 PM, then dinner)
# and makes it "due now"; everything earlier is done (seeded, placeholder photos, NOT on-chain)
# except two gaps; everything later is upcoming.
SEED_NOTES = {  # notes on seeded check-ins (synthetic)
    "hav-h-104": {"vitals-am": "BP 132/78 · pulse 76 · glucose 148 mg/dL", "insulin-am": "6 units, left abdomen",
                  "meds-am": "Taken with applesauce", "breakfast": "Ate about 75%, coffee",
                  "insulin-noon": "4 units, right abdomen", "lunch": "Ate half, encouraged fluids",
                  "activity": "Attended, sang along", "ot-pm": "Dressing practice, 30 min"},
    "hav-h-123": {"vitals-am": "BP 144/86 · glucose 162 mg/dL · weight 182 lb (+1)", "insulin-am": "6 units, right abdomen",
                  "meds-am": "All taken, no complaints", "insulin-noon": "4 units, left abdomen",
                  "lunch": "Low-sodium tray, ate most", "activity": "Attended 20 min"},
    "hav-h-117": {"vitals-am": "BP 128/74 · pulse 72 · O2 97%", "meds-am": "Crushed in puree per order",
                  "breakfast": "Pureed oats, all eaten", "pt-am": "Walked 40 ft with walker",
                  "lunch": "Pureed, thickened liquids, ate 80%", "activity": "Watched, smiled", "ot-pm": "Grip and feeding practice"},
}
SEED_MISSED = {("hav-h-123", "breakfast"), ("hav-h-104", "pt-am")}  # no check-in today
_GENERIC_NOTE = {"meal": "Ate about half", "medication": "Taken, no issues", "vitals": "BP 130/80 · pulse 74",
                 "therapy": "Completed", "activity": "Attended"}

# Family reports already on file when the demo starts (synthetic). Both are from yesterday,
# so they make sense whatever time the demo is seeded.
SEED_DISPUTES = [
    # Daniel: the billed PT session never happened -> referred to the state investigator.
    {"rid": "hav-h-104", "pid": "pt-am", "hour": 14, "min": 10, "reason": "Did not happen"},
    # Linda: the music group didn't happen; the facility has replied.
    {"rid": "hav-h-123", "pid": "activity", "hour": 16, "min": 40, "reason": "Did not happen",
     "response": "Confirmed: it was missed",
     "response_note": "Group was cancelled (activity aide out sick). Walter had a 1:1 visit instead; we called Linda.",
     "responded_by": "LPN-0412", "replied_after": 95},
]


def _hhmm(minutes: int) -> str:
    minutes = max(0, min(23 * 60 + 59, minutes))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@router.post("/care/seed")
def seed(at: str | None = None):
    """Reset + re-time the demo day around real time (or ?at=HH:MM)."""
    if at:
        try:
            h, m = (int(x) for x in at.split(":"))
        except Exception:
            raise HTTPException(400, "at must be HH:MM")
    else:
        now = datetime.now()
        h, m = now.hour, now.minute
    t = h * 60 + m
    reset()
    today = _today()
    local_tz = datetime.now().astimezone().tzinfo
    cur = "am" if t < 10 * 60 + 45 else ("noon" if t < 15 * 60 + 30 else "pm")
    order = {"am": 0, "noon": 1, "pm": 2}
    summary = {"T": _hhmm(t), "round": cur, "done": 0, "missed": 0, "due": [], "upcoming": 0}
    mins = lambda hhmm: int(hhmm[:2]) * 60 + int(hhmm[3:5])
    with _lock:
        for rid in care_db.STORY_IDS:
            plan = [dict(x) for x in db().execute("SELECT * FROM az_care_plan WHERE resident_id=? ORDER BY time", (rid,))]
            # insulin, then pills, then the tray (that's how a med pass goes)
            rank = lambda p: 0 if "insulin" in p["id"] else (1 if p["category"] == "medication" else 2)
            plan.sort(key=lambda p: (order[care_db._bucket(p["time"])], rank(p), p["time"]))
            due_k = 0
            due_off = {"hav-h-104": 3, "hav-h-123": 6, "hav-h-117": 9}.get(rid, 3)
            for k, p in enumerate(plan):
                pid = p["id"].split(":", 1)[1]
                nat = mins(p["time"])
                rnd = care_db._bucket(p["time"])
                after = CATEGORY_WINDOW.get(p["category"], CATEGORY_WINDOW_DEFAULT)[1]
                loose = p["category"] not in ("medication", "meal")   # therapy, activity, vitals
                if order[rnd] < order[cur] or (cur == "am" and pid == "vitals-am") or (loose and nat < t - 30):
                    # earlier round: done (or one of the two gaps), safely before its window closes
                    sched = min(nat, t - after - 15) if pid != "vitals-am" or cur != "am" else min(nat, t - 45)
                    db().execute("UPDATE az_care_plan SET time=? WHERE id=?", (_hhmm(sched), p["id"]))
                    if (rid, pid) in SEED_MISSED:
                        summary["missed"] += 1
                        continue
                    cap = sched + 2
                    cap_iso = datetime.now(local_tz).replace(hour=max(0, cap) // 60 % 24, minute=max(0, cap) % 60,
                                                             second=0, microsecond=0).isoformat()
                    note = SEED_NOTES.get(rid, {}).get(pid) or _GENERIC_NOTE.get(p["category"])
                    db().execute("""INSERT INTO az_check_ins (id, plan_item_id, resident_id, staff_id, day, captured_at,
                                    note, seeded, photo_url) VALUES (?,?,?,?,?,?,?,1,?)""",
                                 (f"seed-{rid}-{pid}", p["id"], rid, p["owner"], today, cap_iso, note,
                                  f"/static/seed/{p['category']}.svg"))
                    summary["done"] += 1
                elif rnd == cur and p["category"] in ("medication", "meal"):
                    # this round's insulin / pills / tray: due right now, a few minutes apart
                    sched = t + due_off + 5 * due_k
                    due_k += 1
                    db().execute("UPDATE az_care_plan SET time=? WHERE id=?", (_hhmm(sched), p["id"]))
                    summary["due"].append(f"{p['owner']} → {rid} {pid} @ {_hhmm(sched)}")
                else:
                    sched = max(nat, t + 45 + 5 * k)
                    db().execute("UPDATE az_care_plan SET time=? WHERE id=?", (_hhmm(sched), p["id"]))
                    summary["upcoming"] += 1
        iso = lambda dt: dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        yday = date.today() - timedelta(days=1)
        # Yesterday: a full day, every task checked in except the two the families reported.
        gaps = {f'{d["rid"]}:{d["pid"]}' for d in SEED_DISPUTES}
        for p in db().execute("SELECT * FROM az_care_plan WHERE resident_id IN (%s)" % ",".join("?" * len(care_db.STORY_IDS)),
                              care_db.STORY_IDS).fetchall():
            if p["id"] in gaps:
                continue
            cap = mins(p["time"]) + 3
            cap_dt = datetime(yday.year, yday.month, yday.day, cap // 60 % 24, cap % 60, tzinfo=local_tz)
            pid = p["id"].split(":", 1)[1]
            note = SEED_NOTES.get(p["resident_id"], {}).get(pid) or _GENERIC_NOTE.get(p["category"])
            db().execute("""INSERT INTO az_check_ins (id, plan_item_id, resident_id, staff_id, day, captured_at,
                            note, seeded, photo_url) VALUES (?,?,?,?,?,?,?,1,?)""",
                         (f"seed-y-{p['id']}", p["id"], p["resident_id"], p["owner"], yday.isoformat(),
                          cap_dt.isoformat(), note, f"/static/seed/{p['category']}.svg"))
        for d in SEED_DISPUTES:
            created = datetime(yday.year, yday.month, yday.day, d["hour"], d["min"], tzinfo=local_tz)
            extra = {}
            if d.get("response"):
                extra = {"response": d["response"], "response_note": d["response_note"],
                         "responded_by": d["responded_by"],
                         "responded_at": iso(created + timedelta(minutes=d["replied_after"]))}
            _save_dispute(d["rid"], f'{d["rid"]}:{d["pid"]}', yday.isoformat(),
                          d["reason"], iso(created), **extra)
        summary["disputes"] = len(SEED_DISPUTES)
        db().commit()
    return summary
