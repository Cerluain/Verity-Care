"""
apps/dashboard/main.py — Verity Care Investigator Dashboard.

Thin FastAPI server:
- Serves `home.html` at `/`, the Investigator (`index.html`) at `/investigator`
- Serves `/data/facilities.json` from the repo root
- Arizona overview + ownership (arizona.py), medicine tiles (medicines.py),
  facility dashboard API (facility_api.py), guardian/staff API (care.py)
- Proxies `POST /chain/commit`  → onchain:8001/commit
- Proxies `GET /chain/{tx}`     → onchain:8001/commit/{tx}
- Proxies `GET /chain/verify`   → onchain:8001/verify

Why proxy instead of browser-to-service direct? One origin → zero CORS fuss, and
the dashboard can swap mock/live upstream URLs without rebuilding the frontend.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Single root .env is the source of truth (gitignored). Falls through to real env vars
# (fly secrets, shell exports) if the file is absent, e.g. on production deploys.
APP_DIR = Path(__file__).parent
REPO_ROOT = APP_DIR.resolve().parents[1]
load_dotenv(REPO_ROOT / ".env")

ONCHAIN_SERVICE_URL = os.getenv("ONCHAIN_SERVICE_URL", "http://localhost:8001")

STATIC_DIR = APP_DIR / "static"
FACILITIES_PATH = REPO_ROOT / "data" / "facilities.json"

app = FastAPI(title="Verity Care — Investigator Dashboard")


@app.middleware("http")
async def no_stale_pages(request: Request, call_next):
    """Pages and static scripts must never come from the browser's cache: without this, Chrome reused an
    old Guardian page when you clicked a link and only showed the new one after Reload."""
    resp = await call_next(request)
    ctype = resp.headers.get("content-type", "")
    if request.method == "GET" and ("text/html" in ctype or request.url.path.startswith("/static/")):
        resp.headers["Cache-Control"] = "no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    if request.method == "GET" and "text/html" in ctype:
        # no-store only stops NEW copies. Browsers that saved an old page earlier (e.g. /guardian?resident=...)
        # keep serving it from cache without asking us. This tells the browser to drop this site's cached
        # pages whenever any page loads. Only the HTTP cache: no cookies or localStorage are touched.
        resp.headers["Clear-Site-Data"] = '"cache"'
    return resp
_http = httpx.Client(timeout=15.0)


# ---------------------------------------------------------------------------
# Hard rate-limit middleware. A single buggy frontend was firing ~25 requests
# per second at /facility/inventory + /investigator/drug-disparity, pegging
# the shared-cpu-1x worker and making every other request (including the
# static HTML page load) take 5-10s. We refuse anything beyond _MAX_RPS per
# client IP + path per second with 429, zero upstream work done. Counted per path so
# one Investigator page load (homes, medicines, ownership) doesn't throttle itself.
# ---------------------------------------------------------------------------
import time as _time
from collections import deque

_MAX_RPS = 3
_rate_log: dict[tuple[str, str], deque] = {}


@app.middleware("http")
async def _rate_limit(request, call_next):
    # Only throttle the known-hot proxy paths. HTML page loads, /care/*,
    # /facilities, /chain/health etc. stay untouched.
    path = request.url.path
    if (path.startswith("/investigator/") or path.startswith("/facility/inventory")) \
            and request.method == "GET":
        ip = request.client.host if request.client else "unknown"
        now = _time.monotonic()
        if len(_rate_log) > 4096:
            _rate_log.clear()
        q = _rate_log.setdefault((ip, path), deque())
        # drop entries older than 1s
        while q and now - q[0] > 1.0:
            q.popleft()
        if len(q) >= _MAX_RPS:
            return JSONResponse(
                {"error": "rate_limited", "retry_after": 1},
                status_code=429,
                headers={"Retry-After": "1"},
            )
        q.append(now)
    return await call_next(request)


# Guardian timeline + live staff photo check-in (Dev A) — see care.py
from care import router as care_router  # noqa: E402
app.include_router(care_router)
from medicines import router as medicines_router  # noqa: E402
app.include_router(medicines_router)
from facility_api import router as facility_router
app.include_router(facility_router)
from arizona import router as arizona_router  # noqa: E402
app.include_router(arizona_router)


# Extra pages on the same site (Dev A): pitch story, guardian view, staff check-in.
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/pitch")
def pitch_page():
    return FileResponse(APP_DIR / "pitch.html", headers=_NO_CACHE_HEADERS)


@app.get("/guardian")
def guardian_page():
    return FileResponse(APP_DIR / "guardian.html", headers=_NO_CACHE_HEADERS)


@app.get("/staff")
def staff_page():
    return FileResponse(APP_DIR / "staff.html", headers=_NO_CACHE_HEADERS)


@app.get("/")
def home():
    return FileResponse(APP_DIR / "home.html", headers={"Cache-Control": "no-store"})


@app.get("/investigator")
def index():
    # Force no-cache so demo pushes land immediately without a hard refresh.
    return FileResponse(APP_DIR / "index.html", headers=_NO_CACHE_HEADERS)


@app.get("/facilities")
def facilities():
    if not FACILITIES_PATH.exists():
        raise HTTPException(500, f"facilities.json missing at {FACILITIES_PATH}")
    return JSONResponse(json.loads(FACILITIES_PATH.read_text()))


# ---- chain-write lock ----
# Off by default. Locks every route that writes on-chain (directly or via apps/onchain)
# and the demo resets that would wipe existing records. Reads stay open.
# Set CHAIN_WRITES_ENABLED=true (here and in apps/onchain) to unlock.
import re as _re  # noqa: E402

CHAIN_WRITES_ENABLED = os.getenv("CHAIN_WRITES_ENABLED", "false").lower() == "true"
_LOCKED_WRITES = _re.compile(
    r"^/(chain/commit|delivery|facility/inventory/commit|admin/reset-demo"
    r"|care/events|care/reset|care/seed"
    r"|facility/api/[^/]+/invoices/upload|facility/api/invoices/[^/]+/anchor)/?$")
_LOCK_MSG = "Chain writes are locked for now. Existing records stay readable."


@app.middleware("http")
async def _chain_write_lock(request: Request, call_next):
    if (not CHAIN_WRITES_ENABLED and request.method not in ("GET", "HEAD", "OPTIONS")
            and _LOCKED_WRITES.match(request.url.path)):
        return JSONResponse({"detail": _LOCK_MSG, "locked": True}, status_code=423)
    return await call_next(request)


@app.get("/chain/lock")
def chain_lock():
    """Read by static/nav.js to lock the sign / record buttons."""
    return {"writes_enabled": CHAIN_WRITES_ENABLED, "message": _LOCK_MSG}


@app.post("/chain/commit")
async def chain_commit(req: Request):
    body = await req.json()
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/commit", json=body)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/sign")
async def sign(req: Request):
    """Proxy to apps/onchain /sign for ed25519 envelope signing (case file)."""
    body = await req.json()
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/sign", json=body)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/admin/reset-demo")
def admin_reset(scope: str = "all"):
    """Proxy the hard-reset button: wipes deliveries + commits in the DB index."""
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/admin/reset-demo", params={"scope": scope})
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/facility/inventory/commit")
async def facility_commit(req: Request):
    body = await req.json()
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/facility/inventory/commit", json=body, timeout=60.0)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/facility")
def facility_page():
    return FileResponse(APP_DIR / "facility.html",
                        headers={"Cache-Control": "no-store, must-revalidate",
                                 "Pragma": "no-cache", "Expires": "0"})


@app.get("/chain/commits")
def chain_commits(facility_id: str | None = None, claim_type: int | None = None, limit: int = 100):
    """Proxy to onchain /commits. Powers the CASE FILE audit timeline."""
    params = {"limit": limit}
    if facility_id is not None: params["facility_id"] = facility_id
    if claim_type is not None:  params["claim_type"] = claim_type
    r = _http.get(f"{ONCHAIN_SERVICE_URL}/commits", params=params, timeout=10.0)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/chain/health")
def chain_health():
    try:
        r = _http.get(f"{ONCHAIN_SERVICE_URL}/health")
        return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=503)


@app.get("/delivery/defaults")
def delivery_defaults():
    r = _http.get(f"{ONCHAIN_SERVICE_URL}/delivery/defaults")
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/delivery")
async def delivery(req: Request):
    """Multipart proxy to apps/onchain /delivery.
    Dashboard-side helper for the Proof-of-Service tab; keeps browser on one origin."""
    body = await req.body()
    r = _http.post(
        f"{ONCHAIN_SERVICE_URL}/delivery", content=body,
        headers={"content-type": req.headers.get("content-type", "")},
        timeout=90.0,
    )
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/deliveries")
def deliveries(facility_id: str | None = None, limit: int = 50):
    params: dict = {"limit": limit}
    if facility_id:
        params["facility_id"] = facility_id
    r = _http.get(f"{ONCHAIN_SERVICE_URL}/deliveries", params=params)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/chain/{tx_hash}")
def chain_get(tx_hash: str):
    r = _http.get(f"{ONCHAIN_SERVICE_URL}/commit/{tx_hash}")
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/chain/verify/by-hash")
def chain_verify(claim_hash: str, claim_type: int | None = None):
    params: dict = {"claim_hash": claim_hash}
    if claim_type is not None:
        params["claim_type"] = claim_type
    r = _http.get(f"{ONCHAIN_SERVICE_URL}/verify", params=params)
    return JSONResponse(r.json(), status_code=r.status_code)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Mount data/demo/ so the facility UI can fetch the staged inventory photo.
_DEMO_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "demo"
if _DEMO_DIR.exists():
    app.mount("/static-demo", StaticFiles(directory=_DEMO_DIR), name="static-demo")
