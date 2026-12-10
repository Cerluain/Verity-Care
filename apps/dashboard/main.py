"""
apps/dashboard/main.py — Verity Care Investigator Dashboard.

Thin FastAPI server:
- Serves `index.html` + static assets at `/`
- Serves `/data/facilities.json` from the repo root
- Proxies `GET /spend/{id}`     → phantom-spend:8003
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
SPEND_API_BASE = os.getenv("SPEND_API_BASE", "http://localhost:8003")
SHIFT_API_BASE = os.getenv("SHIFT_API_BASE", "http://localhost:8002")

APP_DIR = Path(__file__).parent
REPO_ROOT = APP_DIR.resolve().parents[1]
STATIC_DIR = APP_DIR / "static"
FACILITIES_PATH = REPO_ROOT / "data" / "facilities.json"
SPEND_SAMPLES_DIR = REPO_ROOT / "apps" / "phantom-spend" / "samples"

app = FastAPI(title="Verity Care — Investigator Dashboard")
_http = httpx.Client(timeout=15.0)


# ---------------------------------------------------------------------------
# Hard rate-limit middleware. A single buggy frontend was firing ~25 requests
# per second at /facility/inventory + /investigator/drug-disparity, pegging
# the shared-cpu-1x worker and making every other request (including the
# static HTML page load) take 5-10s. We refuse anything beyond _MAX_RPS per
# client IP per second with 429, zero upstream work done.
# ---------------------------------------------------------------------------
import time as _time
from collections import deque

_MAX_RPS = 3
_rate_log: dict[str, deque] = {}


@app.middleware("http")
async def _rate_limit(request, call_next):
    # Only throttle the known-hot proxy paths. HTML page loads, /care/*,
    # /facilities, /chain/health etc. stay untouched.
    path = request.url.path
    if (path.startswith("/investigator/") or path.startswith("/facility/inventory")) \
            and request.method == "GET":
        ip = request.client.host if request.client else "unknown"
        now = _time.monotonic()
        q = _rate_log.setdefault(ip, deque())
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


# ---------------------------------------------------------------------------
# TTL micro-cache for hot proxy endpoints. The Alpine frontend fires these
# dozens of times per second during normal interaction; without this, every
# upstream round-trip serializes on the single shared-cpu-1x worker and the
# whole app grinds to 8-10s per request. 3 second TTL is invisible to humans
# but lets the backend absorb a client that's hammering it.
# ---------------------------------------------------------------------------
_ttl_cache: dict[str, tuple[float, int, bytes]] = {}
_TTL_SECONDS = 3.0


def _cached_proxy(key: str, url: str, params: dict | None = None, timeout: float = 15.0) -> JSONResponse:
    """GET `url`, cache the response body + status for _TTL_SECONDS, serve from
    cache on repeated hits inside the window. Cache is per-key (caller
    includes any variant like facility_id in the key)."""
    import time
    now = time.monotonic()
    hit = _ttl_cache.get(key)
    if hit and now - hit[0] < _TTL_SECONDS:
        return JSONResponse(json.loads(hit[2]), status_code=hit[1])
    r = _http.get(url, params=params or {}, timeout=timeout)
    body = r.content or b"null"
    _ttl_cache[key] = (now, r.status_code, body)
    # Keep the cache from growing unbounded if facility_id values churn.
    if len(_ttl_cache) > 256:
        oldest = sorted(_ttl_cache.items(), key=lambda kv: kv[1][0])[:64]
        for k, _ in oldest: _ttl_cache.pop(k, None)
    return JSONResponse(json.loads(body), status_code=r.status_code)


# Guardian timeline + live staff photo check-in (Dev A) — see care.py
from care import router as care_router  # noqa: E402
app.include_router(care_router)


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
def index():
    # Force no-cache so demo pushes land immediately without a hard refresh.
    return FileResponse(APP_DIR / "index.html", headers=_NO_CACHE_HEADERS)


@app.get("/facilities")
def facilities():
    if not FACILITIES_PATH.exists():
        raise HTTPException(500, f"facilities.json missing at {FACILITIES_PATH}")
    return JSONResponse(json.loads(FACILITIES_PATH.read_text()))


def _auto_anchor_signals(payload: dict, claim_type: int) -> dict:
    """Deprecated: investigator view no longer renders SPEND cards; see
    /investigator/drug-disparity. Retained as a no-op so legacy imports work."""
    return payload


@app.get("/spend/{facility_id}")
def spend(facility_id: str):
    """Try live Abhi service first, fall back to his pre-built sample JSON.
    The 3-signal SPEND cards are no longer rendered in the UI — they've been
    folded into /investigator/drug-disparity. This endpoint stays for backward
    compatibility with older clients + the facility severity badge."""
    payload = None
    try:
        r = _http.get(f"{SPEND_API_BASE}/spend/{facility_id}")
        if r.status_code == 200:
            payload = r.json()
    except Exception:
        pass
    if payload is None:
        sample = SPEND_SAMPLES_DIR / f"{facility_id}.json"
        if not sample.exists():
            raise HTTPException(404, f"no SPEND data for {facility_id}")
        payload = json.loads(sample.read_text())
    return JSONResponse(payload)


@app.get("/pbj/{facility_id}")
def pbj(facility_id: str):
    """MOCK PBJ staffing summary from phantom-spend until Leo's phantom-shift is live."""
    try:
        r = _http.get(f"{SPEND_API_BASE}/pbj/{facility_id}")
        if r.status_code == 200:
            return JSONResponse(r.json())
    except Exception:
        pass
    mock = REPO_ROOT / "data" / "spend" / "pbj-mock.json"
    doc = json.loads(mock.read_text()) if mock.exists() else {"facilities": {}}
    if facility_id not in doc["facilities"]:
        raise HTTPException(404, f"no PBJ data for {facility_id}")
    return JSONResponse({**doc["facilities"][facility_id], "_meta": doc.get("_meta", {})})


@app.get("/shift/{facility_id}")
def shift(facility_id: str):
    payload = None
    try:
        r = _http.get(f"{SHIFT_API_BASE}/shift/{facility_id}")
        if r.status_code == 200:
            payload = r.json()
    except Exception:
        pass
    if payload is None:
        return JSONResponse({"signals": [], "note": "phantom-shift service not yet online"})
    return JSONResponse(_auto_anchor_signals(payload, claim_type=4))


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


@app.post("/facility/inventory/parse")
async def facility_parse(req: Request):
    body = await req.body()
    headers = {"content-type": req.headers.get("content-type", "application/octet-stream")}
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/facility/inventory/parse", content=body, headers=headers, timeout=60.0)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/facility/inventory/commit")
async def facility_commit(req: Request):
    body = await req.json()
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/facility/inventory/commit", json=body, timeout=60.0)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/facility/inventory/snapshot")
async def facility_snapshot(req: Request):
    """Stream the multipart body through to the onchain service."""
    body = await req.body()
    headers = {"content-type": req.headers.get("content-type", "application/octet-stream")}
    r = _http.post(f"{ONCHAIN_SERVICE_URL}/facility/inventory/snapshot", content=body, headers=headers, timeout=60.0)
    return JSONResponse(r.json(), status_code=r.status_code)


@app.get("/facility/inventory")
def facility_inventory(facility_id: str | None = None, limit: int = 20):
    key = f"inv:{facility_id}:{limit}"
    params = {"limit": limit}
    if facility_id: params["facility_id"] = facility_id
    return _cached_proxy(key, f"{ONCHAIN_SERVICE_URL}/facility/inventory", params)


@app.get("/facility/inventory/periods/{facility_id}")
def facility_periods(facility_id: str):
    return _cached_proxy(
        f"periods:{facility_id}",
        f"{ONCHAIN_SERVICE_URL}/facility/inventory/periods/{facility_id}",
    )


@app.get("/facility/inventory/fixture-preview/{facility_id}")
def facility_fixture_preview(facility_id: str, period: str | None = None):
    key = f"fixture:{facility_id}:{period}"
    params = {"period": period} if period else {}
    return _cached_proxy(
        key,
        f"{ONCHAIN_SERVICE_URL}/facility/inventory/fixture-preview/{facility_id}",
        params,
    )


@app.get("/investigator/drug-disparity/{facility_id}")
def investigator_drug_disparity(facility_id: str):
    return _cached_proxy(
        f"drug:{facility_id}",
        f"{ONCHAIN_SERVICE_URL}/investigator/drug-disparity/{facility_id}",
        timeout=15.0,
    )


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
