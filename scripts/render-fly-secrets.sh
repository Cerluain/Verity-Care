#!/usr/bin/env bash
# scripts/render-fly-secrets.sh
# Re-render .fly-secrets/{onchain,dashboard}.txt from the root .env.
# Never prints values. Never commits anything.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"

if [ ! -f .env ]; then
  echo "error: root .env missing. Can't render secrets." >&2
  exit 1
fi

mkdir -p .fly-secrets

python3 - <<'PY'
import os, re
from pathlib import Path

REPO = Path(".")
pairs = {}
for line in (REPO / ".env").read_text().splitlines():
    s = line.strip()
    if not s or s.startswith("#"): continue
    m = re.match(r"^([A-Z_][A-Z_0-9]*)=(.*)$", s)
    if not m: continue
    k, v = m.group(1), m.group(2).strip()
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        v = v[1:-1]
    pairs[k] = v

ONCHAIN_KEYS = [
    "CHAIN", "CHAIN_RPC_URL", "VERITY_COMMIT_ADDRESS", "EXPLORER_BASE_URL",
    "FACILITY_SIGNER_ADDRESS", "FACILITY_SIGNER_PRIVATE_KEY",
    "OMBUDSMAN_SIGNER_ADDRESS", "OMBUDSMAN_SIGNER_PRIVATE_KEY",
    "VERITY_SERVICE_SIGNER_ADDRESS", "VERITY_SERVICE_SIGNER_PRIVATE_KEY",
    "STAFF_SIGNER_ADDRESS", "STAFF_SIGNER_PRIVATE_KEY",
    "ED25519_SIGNING_KEY_B64", "PINATA_JWT", "PINATA_GATEWAY",
]
neon = pairs.get("NEON_DATABASE_URL") or pairs.get("DATABASE_URL", "")

onchain = []
missing = []
for k in ONCHAIN_KEYS:
    v = pairs.get(k, "")
    if v:
        onchain.append(f"{k}={v}")
    else:
        missing.append(k)
        onchain.append(f"# {k}=  MISSING FROM root .env")
onchain.append("MOCK=false")
onchain.append(f"DATABASE_URL={neon}")

dashboard = [
    "ONCHAIN_SERVICE_URL=https://verity-care-onchain.flycast",
    f"DATABASE_URL={neon}",
]

(REPO / ".fly-secrets/onchain.txt").write_text("\n".join(onchain) + "\n")
(REPO / ".fly-secrets/dashboard.txt").write_text("\n".join(dashboard) + "\n")

print(f"rendered .fly-secrets/onchain.txt   ({len(onchain)} lines)")
print(f"rendered .fly-secrets/dashboard.txt ({len(dashboard)} lines)")
if missing:
    print(f"warning: {len(missing)} key(s) missing from .env: {', '.join(missing)}")
PY

echo
echo "Next: paste each file into the fly.io secrets UI:"
echo "  onchain:   https://fly.io/apps/verity-care-onchain/secrets"
echo "  dashboard: https://fly.io/apps/verity-care-dashboard/secrets"
