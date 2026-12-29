"""Postgres store for the guardian timeline, staff check-ins, medication orders and
invoices (Dev A).

Reads DATABASE_URL (the same Neon database the onchain service uses). Tables are named
az_*, separate from the older care_* tables, whose columns differ. Tables are created and
seeded on first use; `reset()` empties the az_* tables only and re-seeds them.

Everything here is SYNTHETIC: residents, guardians, staff. No real people, no PHI.
Go-live = yesterday: days before that have "no records before Verity Care go-live".
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, timedelta
from pathlib import Path

import psycopg2
import psycopg2.extras

REPO_ROOT = Path(__file__).resolve().parents[2]
# Staff photos. Ephemeral on Fly; emptied by /care/reset.
PHOTOS_DIR = Path(os.getenv("CARE_PHOTOS_DIR", "/tmp/verity-care-photos"))
FACILITY_ID = "havasu-nursing-center-az"   # demo facility (build plan A1)
FACILITY_NAME = "Havasu Nursing Center"

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS az_residents (
  id TEXT PRIMARY KEY, name TEXT, age INT, room TEXT, facility_id TEXT, facility_name TEXT,
  admitted TEXT, profile_json TEXT);
CREATE TABLE IF NOT EXISTS az_guardians (
  id TEXT PRIMARY KEY, resident_id TEXT, name TEXT, relation TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS az_staff (
  id TEXT PRIMARY KEY, name TEXT, role TEXT, shift TEXT, facility_id TEXT);
CREATE TABLE IF NOT EXISTS az_assignments (staff_id TEXT, resident_id TEXT, PRIMARY KEY (staff_id, resident_id));
CREATE TABLE IF NOT EXISTS az_care_plan (
  id TEXT PRIMARY KEY, resident_id TEXT, time TEXT, category TEXT, title TEXT, detail TEXT,
  role TEXT, billed TEXT, owner TEXT);
CREATE TABLE IF NOT EXISTS az_check_ins (
  id TEXT PRIMARY KEY, plan_item_id TEXT, resident_id TEXT, staff_id TEXT, day TEXT,
  captured_at TEXT, note TEXT, seeded INT DEFAULT 0, photo_url TEXT, photo_sha256 TEXT,
  claim_hash TEXT, tx_hash TEXT, explorer_url TEXT, signer_role TEXT, mocked INT,
  image_cid TEXT, metadata_cid TEXT, image_url TEXT, metadata_url TEXT, pin_mode TEXT);
CREATE TABLE IF NOT EXISTS az_disputes (
  id TEXT PRIMARY KEY, plan_item_id TEXT, resident_id TEXT, day TEXT, reason TEXT,
  created_at TEXT, route_json TEXT, status TEXT, guardian TEXT,
  response TEXT, response_note TEXT, responded_by TEXT, responded_at TEXT);
CREATE TABLE IF NOT EXISTS az_history (
  resident_id TEXT, day TEXT, kind TEXT, title TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS az_facilities (
  id TEXT PRIMARY KEY, ccn TEXT, name TEXT, city TEXT, state TEXT);
CREATE TABLE IF NOT EXISTS az_medicines (
  id TEXT PRIMARY KEY, name TEXT, strength TEXT, pack TEXT, pack_unit TEXT, units_per_pack DOUBLE PRECISION,
  pricing_unit TEXT, ndc TEXT, nadac_description TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS az_med_orders (
  id TEXT PRIMARY KEY, resident_id TEXT, medicine_id TEXT, dose DOUBLE PRECISION, doses_per_day INT,
  times TEXT, active INT DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS az_invoices (
  id TEXT PRIMARY KEY, facility_id TEXT, supplier_label TEXT, invoice_no TEXT, date TEXT,
  period TEXT, demo INT, source TEXT, note TEXT, photo_cid TEXT, photo_sha256 TEXT,
  tx_hash TEXT, explorer_url TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS az_invoice_lines (
  id TEXT PRIMARY KEY, invoice_id TEXT, medicine_id TEXT, ndc TEXT, qty_packs DOUBLE PRECISION, unit_price DOUBLE PRECISION);
"""

TABLES = ("az_residents", "az_guardians", "az_staff", "az_assignments", "az_care_plan", "az_check_ins",
          "az_disputes", "az_history", "az_facilities", "az_medicines", "az_med_orders", "az_invoices",
          "az_invoice_lines")
NOW = "to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD HH24:MI:SS')"   # SQL for a UTC text timestamp


class DB:
    """One Postgres connection per thread, with the small sqlite3-style API the call sites use:
    `?` placeholders, rows readable by name or position, execute() and commit().

    Reads run in autocommit, so an idle thread never holds a lock. The first write opens a
    transaction and commit() ends it; a failed statement rolls it back."""

    def __init__(self) -> None:
        self._conn = None
        self._in_tx = False

    def _connect(self) -> None:
        url = os.getenv("DATABASE_URL", "").strip()
        if not url:
            raise RuntimeError("DATABASE_URL is not set. The care store needs Postgres: "
                               "set it in the root .env.")
        self._conn = psycopg2.connect(url, connect_timeout=10, cursor_factory=psycopg2.extras.DictCursor)
        self._conn.autocommit = True

    def _run(self, sql: str, params=()):
        """Outside a transaction, reconnect once if the server dropped the idle connection."""
        for attempt in (0, 1):
            try:
                if self._conn is None or self._conn.closed:
                    self._connect()
                cur = self._conn.cursor()
                cur.execute(sql, params)
                return cur
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                self._drop()
                if attempt or self._in_tx:
                    self._in_tx = False
                    raise

    def _drop(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except psycopg2.Error:
                pass
        self._conn = None

    def begin(self) -> None:
        if not self._in_tx:
            self._run("BEGIN")
            self._in_tx = True

    def commit(self) -> None:
        if self._in_tx:
            self._run("COMMIT")
            self._in_tx = False

    def rollback(self) -> None:
        if self._in_tx:
            self._in_tx = False
            try:
                self._conn.cursor().execute("ROLLBACK")
            except (psycopg2.Error, AttributeError):
                self._drop()

    def execute(self, sql: str, params=()):
        if not sql.lstrip()[:6].upper() == "SELECT":
            self.begin()
        try:
            return self._run(sql.replace("?", "%s"), tuple(params))
        except psycopg2.Error:
            self.rollback()
            raise

    def insert_many(self, table: str, rows: list[tuple]) -> None:
        """One round trip for many rows (seeding a remote database row by row is slow)."""
        if not rows:
            return
        self.begin()
        try:
            psycopg2.extras.execute_values(self._conn.cursor(), f"INSERT INTO {table} VALUES %s", rows, page_size=500)
        except psycopg2.Error:
            self.rollback()
            raise


HAVASU_DIR = REPO_ROOT / "data" / "demo" / "havasu"
HAVASU_ID = "havasu-nursing-center-az"
HAVASU_SEEDED_PERIODS = ("2026-09", "2026-10")  # Nov is loaded live in the demo ("Load demo invoice")

# --------------------------------------------------------------------------- seed data
# Staff and family contacts are synthetic (first name + initial). Residents have demo IDs only.
STAFF = [
    ("LPN-0412", "Marcus L.", "LPN", "Day 7a–7p"),   # the one floor nurse in the demo
    ("PT-0907",  "Kevin O.",  "PT",  "Day 8a–4p"),   # therapy owner; not a demo login
]

# The three Guardian / Staff story residents. They are existing Havasu demo residents
# (data/demo/havasu/residents.json), so their medication orders are the same rows the
# Investigator tiles count. Room, age and admitted date come from that file.
# Synthetic first name + last initial for the three story residents, so the demo is easy to narrate.
# Surname initials match their (synthetic) family contacts. Everyone else stays an H-number.
STORY_NAMES = {"H-104": "Rosa D.", "H-123": "Walter K.", "H-117": "Mae T."}


def label(display_id: str | None) -> str | None:
    """Name for a story resident, else the H-number."""
    return STORY_NAMES.get(display_id or "", display_id)


STORY = [
    {"id": "hav-h-104", "guardian": ("Daniel D.", "son"),
     "conditions": ["Type 2 diabetes (insulin)", "Early-stage dementia", "Hip replacement rehab"],
     "allergies": ["Penicillin"], "diet": "Diabetic, soft", "physician": "Dr. A. Ruiz (synthetic)",
     "billing": {"pt_billed": 22, "pt_verified": 9, "ot_billed": 18, "ot_verified": 14},
     "history": [("admission", "Admitted after hip replacement", "Transferred from a local hospital"),
                 ("2025-06-02", "care_plan", "Care-plan meeting", "Daniel attended by phone; insulin increased to 6 units"),
                 ("2025-11-19", "incident", "Fall in bathroom, no injury", "Reported to family the next day"),
                 ("2026-08-30", "hospital", "ER visit: low blood sugar", "Returned same day"),
                 ("2026-10-12", "care_plan", "Quarterly review", "PT continued 5×/week")]},
    {"id": "hav-h-123", "guardian": ("Linda K.", "daughter"),
     "conditions": ["Congestive heart failure", "Hypertension", "Type 2 diabetes (insulin)"],
     "allergies": ["Sulfa drugs"], "diet": "Low sodium, diabetic", "physician": "Dr. M. Chen (synthetic)",
     "billing": {},
     "history": [("admission", "Admitted for long-term care", ""),
                 ("2026-04-17", "hospital", "Hospital stay: fluid overload", "4 days")]},
    {"id": "hav-h-117", "guardian": ("James T.", "husband"),
     "conditions": ["Stroke recovery (left side)", "Dysphagia"], "allergies": [],
     "diet": "Pureed, thickened liquids", "physician": "Dr. A. Ruiz (synthetic)",
     "billing": {"pt_billed": 20, "pt_verified": 19, "ot_billed": 15, "ot_verified": 15},
     "history": [("admission", "Admitted for stroke rehab", "Short-stay Medicare Part A")]},
]
STORY_IDS = tuple(r["id"] for r in STORY)

# Who does each task: Marcus L. (LPN) does everything for all three story residents
# (meds incl. insulin, meals, vitals, activities). Therapy = the physical therapist, who has
# no Staff-page login (so billed PT that never happened shows as not verified).
NURSE_ID = "LPN-0412"


def _owner(rid: str, category: str) -> str:
    return "PT-0907" if category == "therapy" else NURSE_ID


ASSIGN = {  # staff -> residents (derived from task owners)
    "LPN-0412": ["hav-h-104", "hav-h-123", "hav-h-117"],
    "PT-0907": ["hav-h-104", "hav-h-117"],
}

_BUCKET_TITLE = {"am": "Morning medications", "noon": "Midday medications", "pm": "Evening medications"}
_INSULIN_WITH = {"am": "before breakfast", "noon": "with lunch", "pm": "with dinner"}


def _bucket(hhmm: str) -> str:
    h = int(hhmm[:2])
    return "am" if h < 11 else ("noon" if h < 15 else "pm")


def med_plan_items(db: DB, rid: str) -> list[tuple]:
    """Medication tasks generated from the resident's active med_orders (one source with the
    Investigator tiles). Ids depend only on the time bucket: insulin-am/noon/pm, meds-am/noon/pm.
    Returns (id, time, category, title, detail, role, billed)."""
    import nadac
    insulin: dict[str, tuple] = {}
    tabs: dict[str, list] = {}
    for o in db.execute("SELECT * FROM az_med_orders WHERE resident_id=? AND active=1 ORDER BY created_at, id", (rid,)):
        m = nadac.MEDICINES.get(o["medicine_id"])
        if not m:
            continue
        for t in json.loads(o["times"] or "[]"):
            b = _bucket(t)
            if m["kind"] == "insulin_vial":
                insulin[b] = (t, f"{o['dose']:g} units {_INSULIN_WITH[b]}")
            else:
                n = f" × {o['dose']:g}" if o["dose"] != 1 else ""
                tabs.setdefault(b, []).append((t, f"{m['name']} {m['strength']}{n}"))
    out = [(f"insulin-{b}", t, "medication", "Insulin lispro", d, "LPN", None) for b, (t, d) in insulin.items()]
    for b, lst in tabs.items():
        out.append((f"meds-{b}", min(x[0] for x in lst), "medication", _BUCKET_TITLE[b],
                    ", ".join(x[1] for x in lst), "LPN", None))
    return out


def _plan(db: DB, rid: str, story: dict, therapy: list) -> list[tuple]:
    """Full day: vitals, meals, activity, therapy + medication tasks from med_orders."""
    meds = med_plan_items(db, rid)
    on_insulin = any(m[0].startswith("insulin") for m in meds)
    p = [("vitals-am", "07:30", "vitals", "Morning vitals", "Blood pressure, pulse" + (", blood sugar" if on_insulin else ""), "LPN", None),
         ("breakfast", "09:00", "meal", "Breakfast", story["diet"] + " menu", "CNA", None)]
    if "pt" in therapy:
        p.append(("pt-am", "10:30", "therapy", "Physical therapy, 30 min", "Strength and walking", "PT", "Medicare Part B · 2 units"))
    p += [("lunch", "12:00", "meal", "Lunch", story["diet"] + " menu", "CNA", None),
          ("activity", "14:00", "activity", "Music group", "Day room", "CNA", None)]
    if "ot" in therapy:
        p.append(("ot-pm", "15:00", "therapy", "Occupational therapy, 30 min", "Daily-living skills", "OT", "Medicare Part B · 2 units"))
    p.append(("dinner", "17:30", "meal", "Dinner", story["diet"] + " menu", "CNA", None))
    return sorted(p + meds, key=lambda x: x[1])


def sync_med_plan(db: DB, rid: str) -> None:
    """After an order change in the Facility dashboard: regenerate this resident's medication
    tasks. Existing task ids keep their (possibly demo-seeded) time. Residents without a care
    plan (not a Guardian story) are skipped."""
    existing = {r["id"]: r["time"] for r in db.execute(
        "SELECT id, time FROM az_care_plan WHERE resident_id=? AND category='medication'", (rid,))}
    if not existing and not db.execute("SELECT 1 FROM az_care_plan WHERE resident_id=? LIMIT 1", (rid,)).fetchone():
        return
    new = {f"{rid}:{x[0]}": x for x in med_plan_items(db, rid)}
    for full in set(existing) - set(new):
        db.execute("DELETE FROM az_care_plan WHERE id=?", (full,))
    for full, (pid, t, cat, title, detail, role, billed) in new.items():
        if full in existing:
            db.execute("UPDATE az_care_plan SET title=?, detail=? WHERE id=?", (title, detail, full))
        else:
            db.execute("INSERT INTO az_care_plan VALUES (?,?,?,?,?,?,?,?,?)",
                       (full, rid, t, cat, title, detail, role, billed, _owner(rid, cat)))


def _seed_story(db: DB) -> None:
    """Guardian / Staff story at Havasu: staff, family contacts, care plans, history."""
    if db.execute("SELECT 1 FROM az_guardians WHERE resident_id=?", (STORY_IDS[0],)).fetchone():
        return
    db.insert_many("az_staff", [(*x, FACILITY_ID) for x in STAFF])
    db.insert_many("az_assignments", [(sid, rid) for sid, rids in ASSIGN.items() for rid in rids])
    for st in STORY:
        r = db.execute("SELECT * FROM az_residents WHERE id=?", (st["id"],)).fetchone()
        if not r:
            continue
        profile = json.loads(r["profile_json"] or "{}")
        profile.update({k: st[k] for k in ("conditions", "allergies", "diet", "physician", "billing")})
        profile["story"] = True
        profile["care_team"] = [{"id": s, "name": n, "role": ro} for s, n, ro, _ in STAFF if st["id"] in ASSIGN[s]]
        db.execute("UPDATE az_residents SET profile_json=? WHERE id=?", (json.dumps(profile), st["id"]))
        g = st["guardian"]
        db.execute("INSERT INTO az_guardians VALUES (?,?,?,?,?)", ("g-" + st["id"], st["id"], g[0], g[1], "(555) 010-0000"))
        db.insert_many("az_care_plan", [
            (f"{st['id']}:{pid}", st["id"], t, cat, title, detail, role, billed, _owner(st["id"], cat))
            for pid, t, cat, title, detail, role, billed in _plan(db, st["id"], st, profile.get("therapy", []))])
        db.insert_many("az_history", [
            (st["id"], *((r["admitted"], *h) if h[0] == "admission" else h)) for h in st["history"]])


def load_invoice_file(db: DB, path: Path, source: str) -> str:
    """Insert one demo invoice JSON (data/demo/havasu/invoices-*.json). Returns invoice id.
    Re-loading the same invoice_no replaces it."""
    inv = json.loads(path.read_text())
    iid = f"inv-{inv['invoice_no'].lower()}"
    db.execute("DELETE FROM az_invoice_lines WHERE invoice_id=?", (iid,))
    db.execute("DELETE FROM az_invoices WHERE id=?", (iid,))
    db.execute(f"""INSERT INTO az_invoices (id, facility_id, supplier_label, invoice_no, date, period, demo,
                  source, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,{NOW})""",
               (iid, inv["facility_id"], inv["supplier_label"], inv["invoice_no"], inv["date"],
                inv["period"], 1 if inv.get("demo") else 0, source, inv.get("pricing_note")))
    db.insert_many("az_invoice_lines", [
        (f"{iid}-{n}", iid, li["medicine_id"], li["ndc"], li["qty_packs"], li["unit_price"])
        for n, li in enumerate(inv["lines"])])
    return iid


def _seed_meds(db: DB) -> None:
    """Medicines catalog (real NDCs) + Havasu demo residents, orders, Sep/Oct invoices."""
    import nadac  # local import: nadac pulls httpx, only needed here

    db.execute("DELETE FROM az_medicines")
    db.insert_many("az_medicines", [
        (mid, m["name"], m["strength"], m["pack"], m["pack_unit"], m["units_per_pack"],
         m["pricing_unit"], m["ndc"], m["nadac_description"], m["kind"]) for mid, m in nadac.MEDICINES.items()])
    if db.execute("SELECT 1 FROM az_residents WHERE facility_id=? LIMIT 1", (HAVASU_ID,)).fetchone():
        return
    data = json.loads((HAVASU_DIR / "residents.json").read_text())
    f = data["_meta"]["facility"]
    db.execute("DELETE FROM az_facilities WHERE id=?", (f["id"],))
    db.insert_many("az_facilities", [(f["id"], f["ccn"], f["name"], f["city"], f["state"])])
    now = db.execute(f"SELECT {NOW}").fetchone()[0]
    residents, orders = [], []
    for r in data["residents"]:
        profile = {"display_id": r["display_id"], "story": r["story"], "therapy": r["therapy"], "synthetic": True}
        residents.append((r["id"], r["name"], r["age"], r["room"], f["id"], f["name"], r["admitted"], json.dumps(profile)))
        for n, o in enumerate(r["orders"]):
            orders.append((f"{r['id']}:{o['medicine_id']}:{n}", r["id"], o["medicine_id"], o["dose"],
                           o["doses_per_day"], json.dumps(o["times"]), 1, now))
    db.insert_many("az_residents", residents)
    db.insert_many("az_med_orders", orders)
    for p in HAVASU_SEEDED_PERIODS:
        load_invoice_file(db, HAVASU_DIR / f"invoices-{p}.json", source="demo-seed")


def _shift_days(db: DB) -> None:
    """Data seeded on an earlier day: move the seeded check-ins and family reports to today."""
    last = db.execute("SELECT MAX(day) FROM az_check_ins WHERE seeded=1").fetchone()[0]
    n = (date.today() - date.fromisoformat(last)).days if last else 0
    if n > 0:
        shift = "SET day=to_char(day::date + ?, 'YYYY-MM-DD')"
        db.execute(f"UPDATE az_check_ins {shift} WHERE seeded=1", (n,))
        db.execute(f"UPDATE az_disputes {shift}", (n,))


_local = threading.local()
_init_lock = threading.Lock()   # not _lock: callers hold that one around get()
_ready = False


def _setup(db: DB, wipe: bool = False) -> None:
    """Create, seed and re-date in one transaction. The advisory lock keeps two processes
    starting at the same time from seeding twice."""
    db.begin()
    try:
        db.execute("SELECT pg_advisory_xact_lock(20261228)")
        db.execute(SCHEMA)
        if wipe:
            for t in TABLES:
                db.execute(f"DELETE FROM {t}")
        else:
            _shift_days(db)
        _seed_meds(db)
        _seed_story(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def get() -> DB:
    """This thread's handle. The first call in a process creates and seeds the tables."""
    global _ready
    db = getattr(_local, "db", None)
    if db is None:
        db = _local.db = DB()
    if not _ready:
        with _init_lock:
            if not _ready:
                _setup(db)
                _ready = True
    return db


def reset() -> None:
    with _lock:
        _setup(get(), wipe=True)


def GO_LIVE() -> date:
    """Photo-verified records start yesterday in the demo: yesterday is a full, seeded day
    (with the two family reports), earlier days show "records start on ..."."""
    return date.today() - timedelta(days=1)


def days_back(n: int = 7) -> list[str]:
    t = date.today()
    return [(t - timedelta(days=i)).isoformat() for i in range(n)]
