# Design

High-level system design for the Solid app — the backend counterpart to the UI mockups in `../mockups/`.

The mockups show *what the screens are*; this folder describes *what stands behind them*: the data model, the API surface, and the cross-cutting decisions (auth, geo/privacy) that shape both.

## Contents

- **`data-model.md`** — PostgreSQL schema: tables, relationships, enums, indexing, and the search/history query strategy. Written as annotated DDL sketches, not migration-ready SQL.
- **`api-routes.md`** — RESTful API surface mapped onto the data model and the solid state machine, using action sub-resources for state transitions. Includes a privacy/field-visibility table and a transition→endpoint matrix.
- **`deployment.md`** — production on Render behind Cloudflare Access at `wesolid.co`: the shape of the deployment and the step-by-step setup (Access, Blueprint, domain, monitoring), plus the email DNS steps that come next.
- **`email.md`** — *(draft)* add-and-verify an email, password reset by email, change-of-address notices: rules, stateless tokens, sending via Postmark, failure handling.
- **`platonic-solids.md`** — the "collect the five" motif: a playful, non-competitive collectible that maps the five Platonic solids to five firsts in the give/receive loop. Locked mapping + how it's derived.

## Settled decisions (see the docs for rationale)

- **Backend:** PostgreSQL, with **PostGIS** for geospatial proximity search.
- **Auth:** self-managed identity (we store users + hashed passwords) with **server-side sessions** (opaque token in an httpOnly cookie), chosen for instant, user-level revocation — a safety requirement for an 18+ app. Sliding idle expiry + hard absolute cap, with ID rotation and step-up re-auth on sensitive actions (durations centralized as SQL constants).
- **Location & privacy:** a user's *precise* home location is **private** (system-only, used for distance matching); others see only a *coarse* public label. A solid's location is independent of the poster's home, defaults from it, is overridable, and nudges (non-blocking) toward a narrower area when broad. Precise solid detail (exact start point + address note) is shown **only to the asker**; choosing a bid doesn't reveal it — the asker shares it with the chosen helper in the conversation when they're comfortable.

## Open questions

Tracked at the bottom of `data-model.md` under "Decisions & open questions."
