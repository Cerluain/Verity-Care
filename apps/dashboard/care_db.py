"""Postgres (Neon) store for the guardian timeline + staff check-ins (Dev A).

Reads DATABASE_URL (same Neon DB the onchain service uses). No local files, no
volumes. `reset()` wipes the `care_*` tables and re-seeds. Photos land in an
ephemeral directory (CARE_PHOTOS_DIR, defaults to /tmp/verity-care-photos)
because the demo flow clears them on `/care/reset` anyway.

Everything in here is SYNTHETIC: residents, guardians, staff. No real people,
no PHI. Go-live = today: days before today have "no records before Verity
Care go-live".
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool

FACILITY_ID = "mi-casa-life-care-az"
FACILITY_NAME = "Mi Casa Nursing Center"

# Ephemeral photo directory. Cleared on `/care/reset`. Overridable for tests.
PHOTOS_DIR = Path(os.getenv("CARE_PHOTOS_DIR", "/tmp/verity-care-photos"))

_lock = threading.Lock()
_pool: psycopg2.pool.SimpleConnectionPool | None = None
_schema_ready = False


def _db_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. The care store needs Postgres. "
            "Set DATABASE_URL in your root .env (Neon connection string)."
        )
    return url


def _pool_init() -> psycopg2.pool.SimpleConnectionPool:
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.SimpleConnectionPool(1, 5, dsn=_db_url())
    return _pool


@contextmanager
def _conn():
    pool = _pool_init()
    c = pool.getconn()
    try:
        yield c
    finally:
        pool.putconn(c)


# Postgres schema. All identifiers lowercased so psycopg's quoting rules stay quiet.
SCHEMA = """
CREATE TABLE IF NOT EXISTS care_residents (
  id TEXT PRIMARY KEY, name TEXT, age INT, room TEXT,
  facility_id TEXT, facility_name TEXT, admitted TEXT, profile_json TEXT);
CREATE TABLE IF NOT EXISTS care_guardians (
  id TEXT PRIMARY KEY, resident_id TEXT, name TEXT, relation TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS care_staff (
  id TEXT PRIMARY KEY, name TEXT, role TEXT, shift TEXT, facility_id TEXT);
CREATE TABLE IF NOT EXISTS care_assignments (
  staff_id TEXT, resident_id TEXT, PRIMARY KEY (staff_id, resident_id));
CREATE TABLE IF NOT EXISTS care_plan (
  id TEXT PRIMARY KEY, resident_id TEXT, time TEXT, category TEXT,
  title TEXT, detail TEXT, role TEXT, billed TEXT, owner TEXT);
CREATE TABLE IF NOT EXISTS care_check_ins (
  id TEXT PRIMARY KEY, plan_item_id TEXT, resident_id TEXT, staff_id TEXT,
  day TEXT, captured_at TEXT, note TEXT, seeded INT DEFAULT 0,
  photo_url TEXT, photo_sha256 TEXT,
  claim_hash TEXT, tx_hash TEXT, explorer_url TEXT, signer_role TEXT, mocked INT,
  image_cid TEXT, metadata_cid TEXT, image_url TEXT, metadata_url TEXT, pin_mode TEXT);
CREATE TABLE IF NOT EXISTS care_disputes (
  id TEXT PRIMARY KEY, plan_item_id TEXT, resident_id TEXT, day TEXT,
  reason TEXT, created_at TEXT, route_json TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS care_history (
  resident_id TEXT, day TEXT, kind TEXT, title TEXT, detail TEXT);
"""


# ----------------------------------------------------------------------------
# A thin cursor shim so call sites written against sqlite3 keep working:
#   db().execute(sql, params).fetchone() -> dict-like Row
#   db().execute(sql, params).fetchall() -> list[dict-like Row]
#   db().commit()
#
# SQLite uses `?` placeholders; psycopg uses `%s`. The shim auto-translates.
# ----------------------------------------------------------------------------
class _Cursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur)


class _DB:
    """Thin wrapper that keeps a pooled Postgres connection and translates
    sqlite3-style `?` placeholders to psycopg's `%s`."""

    def __init__(self):
        self._pool = _pool_init()
        self._conn = self._pool.getconn()
        self._conn.autocommit = False
        # DictCursor so rows behave like sqlite3.Row (index by name + len/iter).
        # Note: we open a fresh cursor per execute(), to mirror sqlite3 semantics.

    def _translate(self, sql: str) -> str:
        # Fast replace: sqlite uses `?`, psycopg uses `%s`. We don't quote `?`
        # anywhere intentionally (no literal `?` characters in user strings).
        return sql.replace("?", "%s")

    def execute(self, sql: str, params: tuple | list | None = None) -> _Cursor:
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(self._translate(sql), params or ())
        return _Cursor(cur)

    def executescript(self, sql: str) -> None:
        cur = self._conn.cursor()
        cur.execute(sql)

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.rollback()
        finally:
            self._pool.putconn(self._conn)


# --------------------------------------------------------------------------- seed data
STAFF = [
    ("RN-1187",  "Priya S.",  "RN",  "Day 7a–7p"),
    ("LPN-0412", "Marcus L.", "LPN", "Day 7a–7p"),
    ("PT-0907",  "Kevin O.",  "PT",  "Day 8a–4p"),   # therapy owner; not a demo login
]

RESIDENTS = [
    {"id": "res-rosa", "name": "Rosa D.", "age": 82, "room": "214B", "admitted": "2025-03-14",
     "guardian": ("Daniel D.", "son"),
     "conditions": ["Type 2 diabetes (insulin)", "Early-stage dementia", "Hip replacement rehab"],
     "allergies": ["Penicillin"],
     "meds": [("Insulin lispro", "6 units", "with meals"), ("Donepezil", "10 mg", "08:00"),
              ("Lisinopril", "10 mg", "08:00"), ("Atorvastatin", "40 mg", "20:00")],
     "therapy": ["pt", "ot"], "insulin": True, "diet": "Diabetic, soft",
     "physician": "Dr. A. Ruiz (synthetic)", "billing": {"pt_billed": 22, "pt_verified": 9, "ot_billed": 18, "ot_verified": 14},
     "history": [("2025-03-14", "admission", "Admitted after hip replacement", "Transferred from Banner (synthetic)"),
                 ("2025-06-02", "care_plan", "Care-plan meeting", "Daniel attended by phone; insulin increased to 6 units"),
                 ("2025-11-19", "incident", "Fall in bathroom, no injury", "Reported to family the next day"),
                 ("2026-08-30", "hospital", "ER visit: low blood sugar", "Returned same day"),
                 ("2026-10-12", "care_plan", "Quarterly review", "PT continued 5×/week")]},
    {"id": "res-walter", "name": "Walter K.", "age": 88, "room": "108A", "admitted": "2024-09-02",
     "guardian": ("Linda K.", "daughter"),
     "conditions": ["Congestive heart failure", "Hypertension"], "allergies": ["Sulfa drugs"],
     "meds": [("Furosemide", "40 mg", "08:00"), ("Lisinopril", "10 mg", "08:00"), ("Eliquis", "5 mg", "08:00 / 20:00")],
     "therapy": [], "insulin": False, "diet": "Low sodium", "physician": "Dr. M. Chen (synthetic)",
     "billing": {}, "history": [("2024-09-02", "admission", "Admitted for long-term care", ""),
                                ("2026-04-17", "hospital", "Hospital stay: fluid overload", "4 days")]},
    {"id": "res-mae", "name": "Mae T.", "age": 79, "room": "210A", "admitted": "2026-09-21",
     "guardian": ("James T.", "husband"),
     "conditions": ["Stroke recovery (left side)", "Dysphagia"], "allergies": [],
     "meds": [("Eliquis", "5 mg", "08:00 / 20:00"), ("Atorvastatin", "40 mg", "20:00")],
     "therapy": ["pt", "ot"], "insulin": False, "diet": "Pureed, thickened liquids",
     "physician": "Dr. A. Ruiz (synthetic)", "billing": {"pt_billed": 20, "pt_verified": 19, "ot_billed": 15, "ot_verified": 15},
     "history": [("2026-09-21", "admission", "Admitted for stroke rehab", "Short-stay Medicare Part A")]},
]

NURSE = {"res-rosa": "RN-1187", "res-mae": "LPN-0412"}


def _owner(rid: str, category: str) -> str:
    if category == "therapy":
        return "PT-0907"
    if rid == "res-walter":
        return "RN-1187" if category == "medication" else "LPN-0412"
    return NURSE[rid]


ASSIGN = {
    "RN-1187": ["res-rosa", "res-walter"],
    "LPN-0412": ["res-walter", "res-mae"],
    "PT-0907": ["res-rosa", "res-mae"],
}


def _plan(r: dict) -> list[tuple]:
    """(id, time, category, title, detail, role, billed)"""
    p = [("vitals-am", "07:30", "vitals", "Morning vitals", "Blood pressure, pulse" + (", blood sugar" if r["insulin"] else ""), "LPN", None)]
    if r["insulin"]:
        p.append(("insulin-am", "07:45", "medication", "Insulin lispro", r["meds"][0][1] + " before breakfast", "RN", None))
    am = [m for m in r["meds"] if "08:00" in m[2]]
    if am:
        p.append(("meds-am", "08:00", "medication", "Morning medications", ", ".join(f"{m[0]} {m[1]}" for m in am), "RN", None))
    p.append(("breakfast", "09:00", "meal", "Breakfast", r["diet"] + " menu", "CNA", None))
    if "pt" in r["therapy"]:
        p.append(("pt-am", "10:30", "therapy", "Physical therapy, 30 min", "Strength and walking", "PT", "Medicare Part B · 2 units"))
    p.append(("lunch", "12:00", "meal", "Lunch", r["diet"] + " menu", "CNA", None))
    if r["insulin"]:
        p.append(("insulin-noon", "12:15", "medication", "Insulin lispro", r["meds"][0][1] + " with lunch", "RN", None))
    p.append(("activity", "14:00", "activity", "Music group", "Day room", "CNA", None))
    if "ot" in r["therapy"]:
        p.append(("ot-pm", "15:00", "therapy", "Occupational therapy, 30 min", "Daily-living skills", "OT", "Medicare Part B · 2 units"))
    p.append(("dinner", "17:30", "meal", "Dinner", r["diet"] + " menu", "CNA", None))
    pm = [m for m in r["meds"] if "20:00" in m[2]]
    if pm:
        p.append(("meds-pm", "20:00", "medication", "Evening medications", ", ".join(f"{m[0]} {m[1]}" for m in pm), "RN", None))
    return p


SEED_DONE: dict = {}


def _create_schema(c) -> None:
    cur = c.cursor()
    cur.execute(SCHEMA)
    c.commit()


def _wipe(c) -> None:
    cur = c.cursor()
    for t in ("care_check_ins", "care_disputes", "care_history", "care_plan",
              "care_assignments", "care_guardians", "care_residents", "care_staff"):
        cur.execute(f"DROP TABLE IF EXISTS {t}")
    c.commit()


def _seed(c) -> None:
    cur = c.cursor()
    today = date.today().isoformat()
    for sid, name, role, shift in STAFF:
        cur.execute("INSERT INTO care_staff VALUES (%s,%s,%s,%s,%s)",
                    (sid, name, role, shift, FACILITY_ID))
    for sid, rids in ASSIGN.items():
        for rid in rids:
            cur.execute("INSERT INTO care_assignments VALUES (%s,%s)", (sid, rid))
    for r in RESIDENTS:
        profile = {k: r[k] for k in ("conditions", "allergies", "diet", "physician", "billing")}
        profile["meds"] = [{"name": m[0], "dose": m[1], "when": m[2]} for m in r["meds"]]
        profile["care_team"] = [{"id": s, "name": n, "role": ro} for s, n, ro, _ in STAFF if r["id"] in ASSIGN[s]]
        cur.execute("INSERT INTO care_residents VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (r["id"], r["name"], r["age"], r["room"], FACILITY_ID, FACILITY_NAME, r["admitted"], json.dumps(profile)))
        g = r["guardian"]
        cur.execute("INSERT INTO care_guardians VALUES (%s,%s,%s,%s,%s)",
                    ("g-" + r["id"][4:], r["id"], g[0], g[1], "(555) 010-0000"))
        for pid, t, cat, title, detail, role, billed in _plan(r):
            cur.execute("INSERT INTO care_plan VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (f"{r['id']}:{pid}", r["id"], t, cat, title, detail, role, billed, _owner(r["id"], cat)))
        for d, kind, title, detail in r["history"]:
            cur.execute("INSERT INTO care_history VALUES (%s,%s,%s,%s,%s)",
                        (r["id"], d, kind, title, detail))
        for i, (pid, sid, t, note) in enumerate(SEED_DONE.get(r["id"], [])):
            cur.execute("""INSERT INTO care_check_ins (id, plan_item_id, resident_id, staff_id, day,
                           captured_at, note, seeded, tx_hash, signer_role, mocked)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,1)""",
                        (f"seed-{r['id']}-{i}", f"{r['id']}:{pid}", r["id"], sid, today, t, note,
                         "0xseed" + f"{abs(hash((r['id'], pid))) :x}"[:12], "staff"))
    c.commit()


def _already_seeded(c) -> bool:
    cur = c.cursor()
    cur.execute("""SELECT to_regclass('public.care_residents') IS NOT NULL
                   AND EXISTS (SELECT 1 FROM care_residents LIMIT 1)""")
    row = cur.fetchone()
    return bool(row and row[0])


def connect() -> _DB:
    """Return a thin DB handle. First call creates schema + seeds if empty."""
    global _schema_ready
    pool = _pool_init()
    if not _schema_ready:
        with _lock:
            if not _schema_ready:
                raw = pool.getconn()
                try:
                    _create_schema(raw)
                    fresh = not _already_seeded(raw)
                    if fresh:
                        _seed(raw)
                    else:
                        cur = raw.cursor()
                        cur.execute("UPDATE care_check_ins SET day=%s WHERE seeded=1",
                                    (date.today().isoformat(),))
                        raw.commit()
                finally:
                    pool.putconn(raw)
                _schema_ready = True
    return _DB()


def reset() -> None:
    global _schema_ready
    with _lock:
        pool = _pool_init()
        raw = pool.getconn()
        try:
            _wipe(raw)
            _create_schema(raw)
            _seed(raw)
        finally:
            pool.putconn(raw)
        _schema_ready = True


GO_LIVE = date.today


def days_back(n: int = 7) -> list[str]:
    t = date.today()
    return [(t - timedelta(days=i)).isoformat() for i in range(n)]
