"""One-time copy of a local data/care/runtime/care.db (SQLite) into the az_* Postgres tables.

Replaces what is in the az_* tables with the SQLite rows; refuses if they already hold
check-ins, unless --force. The SQLite file is only read. Uses DATABASE_URL from the root .env.

    apps/dashboard/.venv/bin/python scripts/migrate_care_sqlite.py [path/to/care.db] [--force]
"""
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "dashboard"))
load_dotenv(ROOT / ".env")
import care_db  # noqa: E402

args = [a for a in sys.argv[1:] if a != "--force"]
path = Path(args[0]) if args else ROOT / "data" / "care" / "runtime" / "care.db"
if not path.exists():
    sys.exit(f"no SQLite file at {path}")
src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
db = care_db.get()
if db.execute("SELECT 1 FROM az_check_ins LIMIT 1").fetchone() and "--force" not in sys.argv:
    sys.exit("az_check_ins already has rows; pass --force to replace them")

db.begin()
try:
    for table in care_db.TABLES:
        cols = [r[0] for r in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() "
            "AND table_name=? ORDER BY ordinal_position", (table,))]
        # Column names are listed explicitly: an upgraded SQLite file can have them in another order.
        rows = src.execute(f"SELECT {', '.join(cols)} FROM {table.removeprefix('az_')}").fetchall()
        db.execute(f"DELETE FROM {table}")
        db.insert_many(table, rows)
        print(f"{table}: {len(rows)}")
    care_db._shift_days(db)
    db.commit()
except BaseException:
    db.rollback()
    raise
