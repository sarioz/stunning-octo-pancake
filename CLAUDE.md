# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

Implemented and running. **Stack: Python / Django + GeoDjango, PostgreSQL + PostGIS** (server-rendered templates reusing the mockups). The app lives in `server/`; it runs locally via the venv + `runserver`, and is **containerized for portability** — `cp .env.example .env && docker compose up --build` brings up web (gunicorn + WhiteNoise) · db (PostGIS) · redis · scheduler (supercronic) on `http://localhost:8001`. See `README.md`.

What exists:
- `high_level_spec.txt` — the source-of-truth product spec.
- `design/` — system design and decisions: `data-model.md` (Postgres/PostGIS schema), `api-routes.md` (REST surface, action sub-resources), `README.md`, plus the decisions log at the bottom of `data-model.md`. Read these before implementing.
- `mockups/` — plain static HTML/CSS UI mockups (no backend) fulfilling the spec's request for "UI snapshots before building" (spec line 21). Open `mockups/index.html` first: it is the flow map linking every screen and shows the solid state machine. Shared styling is in `mockups/styles.css`; every screen has a dashed "transition note" describing what happens next. These are throwaway visualizations, not a foundation to build the real app on.

## What the app is

A web app (web-only initially) for asking friends/strangers for a "solid" — a small, meaningful, non-professional favor. The product goal is to **normalize asking for help**, which the user considers a gap in existing social platforms. Design and copy should make asking feel lighthearted and low-friction.

## Hard constraints (treat as invariants when modeling or building)

- **No money changes hands.** Agreeing to this is a prerequisite of use. Never add payment, tipping, or compensation features.
- **Out of scope by design:** professional services (legal, medical, counseling, financial) and skilled trades (plumbing, HVAC). Solids are casual favors only.
- **18+ only.** All users must be authenticated and at least 18, because solids often lead to people meeting in real life. Age gating and safety are first-class concerns.

## Domain model

**User** — authenticated, minimal profile: optional home location/area (free-text region like "The Greater New York Area", LinkedIn-style, used for filtering). Identity shown to others is essentially name + location. (The spec's optional LinkedIn URL was deliberately dropped — unverifiable, an impersonation vector; see `design/data-model.md`.)

**Solid** — an ask posted by a user. A solid maps to **one continuous time block**, not a series of sessions/recurring help (the size and actual-time-spent are single durations). Fields include:
- description of the favor
- optional **size** estimate in (person-)hours
- location requirement: `remote` (default), or `required`/`preferred` at a specific location
- **actual time spent** (recorded by the asker at resolution)

**Solid state machine:**
- `open` → posted, accepting bids
- `in_progress` → asker picked a bid
- `resolved` → asker marks complete; asker sets *actual time spent* immediately before this. **Terminal** — a resolved solid cannot be withdrawn or reopened.
- `withdrawn` → cancelled (e.g., deadline passed). A user can withdraw their own solid at any time **except** when it is `resolved`.
- Allowed transitions: `open ↔ in_progress` (can move back to `open` if things fall through), `in_progress → resolved`, and `open`/`in_progress` → `withdrawn`.

**Bid** — a user expresses willingness to fulfill an `open` solid. The asker chooses one bid, which moves the solid to `in_progress`. Asker and chosen bidder then communicate via in-platform messaging to arrange details.

**Solid history (per user)** — viewable by others; nice-to-have, may be deferred for UX reasons:
- count + total hours of solids the user has *completed* (fulfilled for others)
- count + total hours of *resolved* solids the user *asked for*
- counts of the user's `open` and `in_progress` solids

**Search** — over `open` solids, by distance/proximity and by number of hours. Design data so this scales (the spec assumes possible large scale).

## Working notes

- When the spec and code disagree, the spec is the source of intent — but confirm with the user before encoding any detail the spec leaves ambiguous (e.g., messaging persistence, how proximity is computed, what "location" resolves to geographically).
- Several history/search features are explicitly flagged as nice-to-haves; don't treat them as blocking for an initial cut.
