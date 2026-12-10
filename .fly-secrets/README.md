# fly.io secrets (paste-ready)

Files in this directory are **gitignored**. They are rendered from the root `.env` by `scripts/render-fly-secrets.sh` (see below).

## How to use (fastest path)

1. **onchain.txt** → go to https://fly.io/apps/verity-care-onchain/secrets → click **"Add secrets"** → paste the whole file content → **Save**.
2. **dashboard.txt** → go to https://fly.io/apps/verity-care-dashboard/secrets → click **"Add secrets"** → paste the whole file content → **Save**.

Fly's UI accepts a bulk paste of `KEY=VALUE` lines, one per line.

Each app auto-restarts once secrets land. Give it ~20 seconds, then hit the public URLs to verify.

## Re-render after editing root `.env`

```
bash scripts/render-fly-secrets.sh
```

Re-reads root `.env`, rewrites `onchain.txt` + `dashboard.txt`. Never commits. Never prints values to terminal.
