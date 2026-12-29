# AGENTS.md — Verity Care (VillageHacks '26 Lite)

Any AI assistant run from this directory (Claude Code / Cursor / Codex / Hermes) should load this file first, then read the `contexts/` folder in full before acting.

## One-line pitch

Verity Care — a continuous, verifiable transparency layer for US nursing home spending and staffing, targeted at state Medicaid Fraud Control Units.

Scope and primary signal are still converging. See `contexts/01-project-brief.md` for the live direction.

## Hard constraints

- Event: VillageHacks '26 Lite, ASU Tempe, SCOB 228. Nov 22 2026, 11:00 AM MST – 11:45 PM MST. ~12h 45m total.
- Format: in-person, single judging axis ("challenge solution" — innovation + technical quality + real-world impact).
- Judges: one tech, one government-adjacent domain. No sponsor prize matrix on this edition.
- Time left at scaffold time: ~6–7 hours of real build time before demo rehearsal.
- Team size: ~2–3, roles TBD. See owner map below once filled.

## Non-negotiables

- Grounding: every data point in the demo must trace to a real public source (CMS ASP file, NADAC, OpenPayments, DOJ settlement, OIG report) or be clearly labelled "synthetic / illustrative" in the UI. No invented stats passed off as real.
- No facility cooperation assumed: the pitch's moat is that this works without needing the nursing home to expose its EHR. Any feature that requires facility APIs is out of scope for the demo.
- Privacy: no real resident names / PHI, even in mock data. Use obviously-synthetic identifiers.
- Scope discipline: 60–90 second demo arc drives everything. If a feature doesn't appear in the arc, it doesn't get built in the next 6 hours.

## Rules for AI agents reading this

1. Read `contexts/01-project-brief.md` + every file under `contexts/` before proposing changes.
2. Before writing code, confirm the demo arc section of `contexts/01-project-brief.md` is settled. If not, surface that and wait.
3. Do not commit secrets. `.env` is gitignored. Every new env var needs a matching `.env.example` entry in the same commit.
4. Prefer static JSON + pre-baked scenarios over live data ingestion for anything in the demo arc. Reliability > novelty under this time budget.
5. When writing asks into a teammate's `contexts/<name>.md`, use the TODO-list format: `[ ]` checkbox, priority marker, time estimate, one-line goal, code sketch where applicable. No prose asks.
6. When a design decision is reversed mid-hack, update BOTH `AGENTS.md` and `contexts/01-project-brief.md` atomically. Do not leave stale text that contradicts the new direction.

## Secrets rule

Every third-party API key / token / credential MUST have a matching `.env.example` in the same commit it's introduced. Service-local → `apps/<app>/.env.example`. Cross-app → repo-root `.env.example`.

## Owner map

- Saswata (SD17, Dev C) — dashboard shell, chain (`apps/onchain`, `contracts/`), Voice, Case file, pitch narration
- Abi (Dev A) — SPEND (`apps/phantom-spend`), SPEND tab table + graph, pitch page, guardian + staff views (`apps/dashboard/{pitch,guardian,staff}.html`, `care.py`)
- Leo (Dev B) — SHIFT / staffing (`apps/phantom-spend`'s mock PBJ is a stand-in until his service lands)

## Current status

**Update Dec 10, 2026 (Phase 5 built).** `/` is now a Home page with role cards; the Investigator moved to `/investigator` (Arizona overview of 140 homes, Known cases, facility view with Spending · Ownership · Guardian reports · Case file). The phantom-spend service (:8003) and the staffing endpoints are no longer used; the demo needs only the dashboard (:8000) and onchain (:8001). Details in `contexts/12-change-log.md`.

**Updated Dec 9, 2026: see `contexts/11-arizona-live-flow-plan.md` (agreed, not yet built).** Arizona-first with live CMS facility, ownership and NADAC data; staffing is removed (Leo's module did not land); neutral "Review priority" wording for real facilities; guardian disputes use a fixed list of reasons. Where older text below conflicts, the Dec 9 plan wins.

**Updated Nov 22 evening — see "Direction update" at the top of `contexts/01-project-brief.md`.** In short: one site, three views (investigator `/`, guardian `/guardian`, staff `/staff`) plus a sourced pitch page `/pitch`; chain is in (Base Sepolia); staffing is in (Leo). The paragraph below is the original locked text, kept for history.

**LOCKED. Build phase starting.** *(original)*

Research complete, direction frozen. Read in order: `contexts/01-project-brief.md` (pitch + scope + stack), `contexts/02-fraud-research-brief.md` (what the fraud actually is, why price-scraping is a strawman), `contexts/03-demo-plan.md` (hour-by-hour schedule + full pitch script).

Headline (original): we build a 3-signal fraud detector fusing (1) reference-price delta, (2) ownership-graph overlap, (3) PBJ volume-vs-census sanity. Single HTML dashboard + FastAPI + static JSON. ~~No chain.~~ (reversed: chain in) No ZK. No Vapi in v1.

Target buyer: state Medicaid Fraud Control Units.
