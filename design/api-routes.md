# API routes

RESTful HTTP API for the Solid app, sitting over the schema in [`data-model.md`](./data-model.md). Written as annotated **sketches** — indicative paths, payloads, and the rule each route enforces, not framework-specific code. Read the data model first; this doc assumes its tables, enums, and state machine.

State transitions use **action sub-resources** (`POST /solids/{id}/resolve`) rather than `PATCH {status}`, because our transitions carry side effects that map 1:1 to the state machine (resolve records hours; choose spawns a conversation; withdraw cascades to bids).

---

## Conventions

- **Base:** `/api/v1`. JSON in/out (`Content-Type: application/json`).
- **Auth:** cookie session — an opaque `sid` cookie (`HttpOnly; Secure; SameSite=Lax`) backed by the `sessions` table (see the auth design in the data model). No token in the body or URL.
- **CSRF:** every **mutating** request (`POST`/`PATCH`/`DELETE`) must carry a CSRF token header (`X-CSRF-Token`); safe reads (`GET`) are exempt. **Exception (as built):** logout skips the check, so a page left open from before the latest sign-in (login rotates the token) can still log out; the `SameSite=Lax` session cookie means a cross-site POST logs no one out. Any other stale-token POST gets a readable "page out of date" page (`CSRF_FAILURE_VIEW`) instead of Django's bare 403.
- **IDs** are uuids; **timestamps** are ISO-8601 UTC strings.
- **Pagination:** list endpoints are keyset — `?cursor=<opaque>&limit=<n>` (default 20, max 100) — returning `{ items, next_cursor }`. No `OFFSET` (matches the data-model search strategy).
- **Idempotency:** transition actions are safe to retry — re-issuing a transition already applied returns `409` (see below), never double-applies.

### Status codes

| Code | Used for |
|------|----------|
| `200` | successful read / action returning a body |
| `201` | resource created (signup, post solid, place bid, post message) |
| `204` | successful action with no body (logout, mark-read) |
| `400` | malformed / failed validation |
| `401` | not authenticated (no/expired session) |
| `403` | authenticated but not allowed (not the owner/participant) |
| `404` | not found **or** deliberately hidden — see privacy note |
| `409` | conflict: illegal state transition, duplicate bid, posting to an archived thread |

### Error shape

```json
{ "error": { "code": "bid_already_exists", "message": "You've already bid on this solid.", "details": {} } }
```

### `404` vs `403` (existence hiding)

For resources a user shouldn't even know exist (someone else's conversation, a private profile field), prefer **`404`** over `403` so we don't confirm the resource is real. Use `403` only where ownership is already implied (e.g. acting on *your* solid's sub-resource).

---

## Privacy & field visibility

The data model splits private (matching/safety) from public (display) fields. The API enforces that split — **private fields never appear in a response to anyone but their owner.** (The chosen helper learns a solid's precise start only when the asker posts it into the conversation — see `share-location` — not through any field.)

| Field | Owner sees | Public / others see | Chosen helper sees |
|-------|:---------:|:-------------------:|:------------------:|
| `users.username`, `email`, `birth_year` | ✅ | ❌ | ❌ |
| `users.home_point`, `home_place_name`, `home_granularity` | ✅ | ❌ | ❌ |
| `users.home_label` (coarse) | ✅ | ✅ | ✅ |
| `solids.location_point` (start coords) | ✅ | ❌ (only a computed distance\*) | ❌ |
| `solids.location_label` (coarse start) | ✅ | ✅ | ✅ |
| `solids.location_precise_note` (start address/buzzer) | ✅ | ❌ | ❌ (until the asker shares it in the thread) |

All three location fields describe the favor's **starting point** — where the helper shows up to begin (a ride's pickup, not its destination) — which is what `distance_m` measures from. Feed results expose `location_label` + a server-computed `distance_m`, never raw coordinates. `distance_m` is only present when the viewer has a `home_point`.

> **\* "only a computed distance."** Others never receive a solid's coordinates — only a single scalar the server derives on the backend: `distance_m = ST_Distance(solid.location_point, viewer.home_point)`, rendered as e.g. "~1.5 mi away." This gives **proximity, not position**: it's the distance from the viewer's *own* `home_point` (the one location they already know), so it places the solid *somewhere on a circle* around them — it can't be inverted back into coordinates. Paired with the coarse `location_label` others do see ("Midtown East, Manhattan, New York"), it's enough to browse and judge relevance without the system ever handing out the precise spot. Absent a viewer `home_point`, there's nothing to compute against, so `distance_m` is omitted and the feed nudges them to set a home location.

### Step-up re-authentication

Endpoints marked **🔒 step-up** require the password to be re-proven even within a valid session: change password, deactivate account. *Implemented:* step-up is an **inline password field on each sensitive form** (the change-password form already requires the old password; the deactivate form takes the password). The session-window `POST /auth/reauth` variant below is deferred to the session-lifecycle work.

---

## Auth & session

### `POST /auth/signup` → `201`
Body: `name`, `username`, `password`, `date_of_birth`, `agree_18` (must be true), `agree_no_money` (must be true); optional `home` (place → `home_point`/`home_place_name`/`home_granularity`, server derives `home_label`).
Rules: reject if `date_of_birth` implies age < 18 (`400`); **the exact date is then discarded — only `birth_year` + `adult_verified_at` are persisted** (see data model). Both agreements required. `username` must be lowercase letters and digits only (never an `@`), within `USERNAME_MIN_LENGTH`..`USERNAME_MAX_LENGTH`, and unique (`409` if taken); it is private and immutable. **No email is collected at signup** — it can be added later, optionally (flow deferred; see below). Creates the user and opens a session (sets `sid`).
*Planned (invite-only launch):* signup will additionally require a valid `invite_code` — see Deferred → Invites.

### `POST /auth/login` → `200`
Body: `username` (matched case-insensitively — stored usernames are lowercase), `password`, `remember_me` (bool → `sessions.persistent`).
Rules: verify hash; on success create a session (id rotated fresh — no fixation), set `sid`; `expires_at = now() + const_session_idle_remember()|_default()`, `absolute_expires_at` from the column default. Invalid credentials → `401` (generic message).

### `POST /auth/logout` → `204`
Deletes the current session row (instant revocation).

### `POST /auth/logout-all` → `204`
Deletes all of the user's sessions (`WHERE user_id = me`).

### `POST /auth/reauth` → `200`
Body: `password`. Marks the current session step-up-verified for a short window; gate for 🔒 endpoints.

### `GET /me` → `200`
The authenticated user's **full** record (private view): profile + `username`/`email` (if any)/`birth_year`/home fields + history stats. `401` if unauthenticated.

---

## Users & profile

### `GET /users/{id}` → `200`
**Public** profile only: `name`, `home_label`, and history stats (completed count/hours, resolved-as-asker count/hours, live open/in_progress counts — from the data-model derived queries). Never `username`/`email`/`birth_year`/precise location — the username is a private sign-in handle; others identify a member by name + location. Deactivated users → `404`.

### `PATCH /me` → `200`
Update `home` (send a place; server re-derives `home_label`, stores private point). Partial. **`name` is not editable** — it's set at signup (where users are encouraged to use their real name and told it can't be changed later) and changeable only by an admin — an out-of-band path the UI deliberately doesn't advertise — since name + location is how members recognize each other.

### `PATCH /me/password` → `200` · 🔒 step-up
Body: `old_password`, `new_password`. Verifies the old password, validates the new one, and **revokes the user's other sessions** while keeping the current one. *Implemented:* changing the password rotates Django's session-auth hash, which invalidates every other session on its next request; `update_session_auth_hash` re-primes the current session.

*Username is immutable.* There is no change-username endpoint: `username` is the login identifier, fixed at signup. (A support/admin path could change it out of band, but users cannot.)

*Email is optional and added later.* Signup collects no email. **Built** (design: `email.md`), as server-rendered HTML routes:
- `GET/POST /me/email/` · 🔒 step-up (current password): add or change the address. It's held as *pending* and a verification link is sent; any verified address keeps working meanwhile.
- `POST /me/email/resend/`: resend the link (per-user cooldown).
- `GET /email/verify/<token>/`: follow the link (no login needed). The pending address becomes the verified `email`, other accounts' pending claims on it are dropped, and the previous address (if any) gets a change notice.
- `GET/POST /password-reset/`: by username **or** email. Always the same answer (no enumeration); emails the username and a link, if the account is active and has a verified email.
- `GET/POST /password-reset/<uidb64>/<token>/`: Django's reset-link view: single-use token, new password typed twice; **revokes all of the user's sessions**.

Without a verified email there is still no self-service reset: a forgotten password then needs an admin reset.

### `DELETE /me` → `204` · 🔒 step-up — **deactivate (terminal)**
Soft-delete: set `deactivated_at` + `is_active=false`, revoke all sessions. Terminal — `is_active=false` blocks re-login, so there is no self-service reactivation (support/admin only). **Cascade:** the user's own `open`/`in_progress` asks are withdrawn (bids → `ask_withdrawn`, conversations archived) and their non-terminal bids (`pending`/`chosen`) are retracted (a `chosen` bid drops the other party's solid back to `open`), so nothing live dangles. Resolved solids and terminal bids are untouched, so hours they contributed still count toward the *other* party's history (per data-model decision). The user drops from feed/search and their public profile `404`s, but they remain visible (name shown un-linked, tagged "deactivated") to counterparties they already transacted with.

---

## Solids (asks)

### `GET /solids` → `200` — feed / search
Query: `radius_m`, `max_hours`, `include_remote` (default true), `cursor`, `limit`.
Runs the data-model proximity+size query against `open`, non-expired solids (`expires_at IS NULL OR expires_at > now()`); distance measured from the caller's private `home_point`. Each item: `id`, `description`, `size_hours`, `location_label`, `location_mode`, `distance_m?`, `expires_at`, asker's public identity. If the caller has no `home_point`, in-person distance filtering is disabled and the response flags a nudge to set a home location. Excludes the caller's own asks, asks they've already bid on (no re-bidding), and asks from users walled by a block in either direction.
*Implemented (web feed):* `cursor` is an **opaque keyset token** over the sort key `(distance NULLS LAST, created_at DESC, id DESC)`; the page size is **server-fixed** (no client-tunable `limit` yet). The template surfaces it as a "Show more →" next-page link that preserves the active filters.

### `POST /solids` → `201`
Body: `description`, optional `size_hours`, `location_mode` (`remote`|`preferred`|`required`), place fields when not remote (server sets `location_point`/`location_label`/`location_granularity`), optional `location_precise_note`, and `expires_at` (defaults via `const_solid_default_expiry`, overridable). The location is the favor's **starting point** (where the helper begins — a ride's pickup, not its destination), which is what proximity search matches on; a destination goes in `description`. Enforces the data-model `loc_shape` rule. Owner = caller. Starts `open`.

### `GET /solids/{id}` → `200`
Full detail. **Privacy-aware:** `location_precise_note` and raw coordinates are included **only for the asker** — choosing a bid no longer auto-reveals the exact spot. The asker reveals it to the chosen helper on their own terms, by posting it into the conversation (`POST /conversations/{id}/share-location`). Everyone else (including the chosen helper, until it's shared) gets only `location_label` (+ `distance_m` if applicable).

### `PATCH /solids/{id}` → `200`
Asker-only. Edit `description`/`size_hours`/location/`expires_at` while `open` (`403` if not owner; `409` if not `open`).

### `POST /solids/{id}/withdraw` → `200` — **transition**
Asker-only. `open`|`in_progress` → `withdrawn` (`withdrawn_reason = 'asker'`). Cascade: every non-terminal bid → `ask_withdrawn`; any open conversation is archived. `409` if already terminal.

### `POST /solids/{id}/reopen` → `200` — **transition** (fall-through)
Asker-only. `in_progress` → `open`. The chosen bid → `canceled_by_asker`, `chosen_bid_id` cleared; its conversation is archived (read-only). Other never-chosen bids stay `pending` and pickable. `409` unless currently `in_progress`.

### `POST /solids/{id}/resolve` → `200` — **transition** (happy path)
Asker-only. Body: `actual_hours` (required — set immediately before resolving). `in_progress` → `resolved`. The chosen bid → `fulfilled`; every other still-`pending` bid → `ask_resolved_by_another`; the conversation's `grace_until = resolved_at + const_conversation_grace()`. `409` unless `in_progress`; `400` if `actual_hours` missing.

### `POST /solids/{id}/extend` → `200`
Asker-only. Resets `expires_at = now() + const_solid_default_expiry()`, keeping the same solid and its bids. Allowed only while `open` **and** within `const_solid_extend_window()` of expiry (the same window that surfaces the "expiring soon" nudge); `403` if not owner, `409` once lapsed or not `open`. No state change. Once lapsed, the only path is to withdraw and post a new ask.

### `GET /solids/{id}/bids` → `200`
Asker-only list of bids on their solid (each with bidder public identity, `note`, `status`). `403` otherwise.

### `GET /me/solids` → `200`
The caller's own asks, grouped/filterable by `status` — the **"Asks I posted"** section of the "My solids" dashboard, shown *first*, above the bids section from `GET /me/bids`.

---

## Bids

### `POST /solids/{id}/bids` → `201`
Place a bid. Body: optional `note`. Rules: solid must be `open` (`409`); caller ≠ asker (`403`); no existing `(solid, bidder)` row (`409 bid_already_exists`) — this also blocks re-bidding after any terminal state. Starts `pending`.

### `POST /bids/{id}/choose` → `200` — **transition**
Asker-only (owner of the bid's solid). Solid `open` → `in_progress`; this bid → `chosen`, `solids.chosen_bid_id` set; **creates the `conversations` row** anchored to `bid_id` (unlock). `409` if the solid isn't `open`.

### `POST /bids/{id}/withdraw` → `200` — **transition**
Bidder-only (owner of the bid). `pending`|`chosen` → `withdrawn_by_bidder`, `ended_at` set. If it was the chosen bid, the solid falls back to `open` and the conversation is archived. `409` if already terminal.

### `GET /me/bids` → `200`
Bids the caller has placed, with derived status and the solid's public summary — the **"Solids I'm helping with"** section of the "My solids" dashboard, shown *below* the asks from `GET /me/solids`.

---

## Conversations & messages

Threads exist only once a bid is chosen (solid `in_progress`) — the unlock rule. Anchored to the chosen bid; a solid that cycles through helpers has one thread per stint.

### `GET /conversations` → `200` — inbox
The caller's threads (`asker_id = me OR helper_id = me`), sorted by `last_message_at` desc, keyset-paged. Each: other participant's public identity, solid summary, `last_message_at`, `unread` (`last_message_at > my_last_read_at`), and a `read_only` flag (archived / past grace). Groups: active vs recently-resolved.

### `GET /conversations/{id}` → `200`
Participant-only (`404` otherwise). Thread metadata + messages (keyset-paged, oldest→newest or reverse). Includes `writable` (`archived_at IS NULL AND now() <= grace_until`).

### `POST /conversations/{id}/messages` → `201`
Participant-only. Body: `body` (non-empty). Allowed only while `writable`; posting to an archived/expired-grace thread → `409 conversation_read_only`. Updates `last_message_at`.

### `POST /conversations/{id}/read` → `204`
Advances the caller's `asker_last_read_at`/`helper_last_read_at` to now (clears unread).

### `POST /conversations/{id}/share-location` → `200` — asker reveals the exact start point
**Asker-only** (`403` otherwise). Posts the solid's exact start location — coarse label + precise note (if any) + an OpenStreetMap link to the coordinates — into the thread as a normal message, so the chosen helper finally sees the precise spot, on the asker's terms. No-op with a message if the solid is remote/point-less; blocked when the thread is read-only. The asker also gets a copy-pasteable panel of this text in the conversation UI (rendered only for them).

---

## Notifications

In-app only this cut (no email/push) — persisted rows surfaced via a nav-bell badge and a list page. Emitted **only from user-action views**, so block-cascade and moderator/deactivation takedowns (which reuse the same transitions through the shared helpers) stay silent. Copy/icon/deep-link are derived from the row's `type` at render time (nothing denormalized). Events (recipient): **bid placed** (asker), **bid chosen** (bidder), **solid fulfilled** (chosen bidder), **ask withdrawn** (chosen bidder only — pending bidders silent), **ask reopened** (released bidder), **chosen bid withdrawn** (asker). By design we never notify on non-selection (not-chosen bidders, resolved-by-another).

### `GET /me/notifications` → `200`
The caller's notifications, newest first (recent slice). **Viewing marks all unread read** (visiting *is* the acknowledgement) so the badge clears next load; the response still marks which rows were new. Each row: derived one-line message, icon, relative time, and a deep link (chosen-bid → the thread; otherwise the ask).

### unread badge + `GET /me/notifications/unread.json` → `200`
The unread count (`recipient = me AND read_at IS NULL`, backed by a partial index) is injected into every page via a context processor for the initial nav 🔔 badge. A tiny JSON endpoint (`{ "count": N }`) lets a lightweight nav poll keep the badge live between page loads — no dropdown, in keeping with the server-rendered, no-JS-required page.

---

## Safety — blocks & reports

Backs the `user_blocks` / `reports` tables. A **block** is a silent, symmetrically-enforced wall across feed, detail, bidding, and messaging; a **report** always names a user, optionally with an artifact as context. Reports are write-only for users — triage is admin-side (no public moderation API this cut).

### `POST /users/{id}/block` → `204`
Wall the target user. **Idempotent** — re-blocking is a no-op `204`. Runs the sever cascade: **every** non-terminal bid between the pair terminates (blocker-as-asker → `canceled_by_asker`; blocker-as-bidder → `withdrawn_by_bidder`), each `chosen` bid drops its solid back to `open` and archives its conversation — so **all** shared threads end at once. Cannot block yourself (`400`); `404` if the target doesn't exist or is deactivated.

### `DELETE /users/{id}/block` → `204`
Remove the wall — restores visibility going forward; does **not** resurrect severed arrangements. Idempotent (`204` even if no block existed).

### `GET /me/blocks` → `200`
Users the caller has blocked — the "manage blocked people" screen; each with public identity + an unblock affordance. Keyset-paged.

### `POST /users/{id}/report` → `201`
Report a user with no artifact context (e.g. from their profile). Body: `reason` (enum), optional `details`. Server sets `reported_user_id = {id}`. Cannot report yourself (`400`).

### `POST /solids/{id}/report` → `201`
Report a solid. Any signed-in member who can see the solid may report it. Server sets `reported_user_id = solid.asker`, `solid_id = {id}`. Body: `reason`, optional `details`.

### `POST /bids/{id}/report` → `201`
Report a bid. Asker-only (bids are visible only to their solid's asker — see `GET /solids/{id}/bids`); `403`/`404` otherwise. Server sets `reported_user_id = bid.bidder`, `bid_id = {id}`.

### `POST /messages/{id}/report` → `201`
Report a message. Participant-only (`404` otherwise, existence-hiding). Server sets `reported_user_id = message.sender`, `message_id = {id}`.

> Blocking someone doesn't hide the report path — you can report a user you've walled. Reports have no read/list endpoint; they surface only in admin triage (`handled_at`/`handled_by`).

> **Implemented (web):** blocks/unblocks are POST forms (`block_user`/`unblock_user`) with a `/me/blocks/` management page; the four report routes render a shared `report.html` form (`ReportForm`: reason radio + optional details). A submitted report lands on a confirmation page (`report_done.html`) that **offers a follow-up block** of the reported user (skipped if already blocked) — report and block stay distinct actions but can be done in one flow. A second open report on the same target is blocked (the affordance shows "Reported — under review"). Existence-hiding is real — a walled solid/profile/bid/message `404`s. Since the app is server-rendered (no separate JSON API yet), these are HTML routes rather than the JSON verbs sketched above, but the rules and side effects match.

---

## Places (geocoding support)

### `GET /places/search?q=` → `200`
Autocomplete for location entry (profile home + solid location). **Unauthenticated** — the picker runs on the signup page before an account exists; abuse is bounded by the cache + per-second bucket + daily quota below (per-IP throttling is a later hardening). Returns candidates: `{ display_name, place_name, coarse_label, point, granularity }`. Powers the private-precise / derived-coarse-public-label split and the non-blocking "this area is broad — want to narrow it?" nudge (when `granularity` is coarser than `neighborhood`). **Region-level results (state/country/county) are always excluded** — a selectable area must be finer than a US state. `?addresses=1` additionally allows **street-address** results (used for a solid's start location, whose exact spot the asker may later share with the chosen helper); without it (home location) only `locality`/`neighborhood` areas are returned (`tag=place:*`). In both cases the response carries the precise `display_name` and a `coarse_label` at neighborhood-plus-borough level, anchored with its state (US) or country for disambiguation (e.g. "Midtown South, Manhattan, New York"; "Glendale, California" — never *finer* than the neighborhood; the region anchor only makes it coarser, and repeated components are de-duplicated), so the caller can store the precise point/address privately while exposing only the coarse label publicly. Thin proxy over an external **geocoder** — **LocationIQ** (OSM-based, free tier) to start, swappable to a self-hosted **Photon** later behind this same endpoint; no data stored here. OSM data → ODbL attribution required.

**Rate/quota limiting.** LocationIQ's free tier caps both request rate and daily volume (the provider's stated per-second and per-day limits, dated, live in `core/geocoding.py`). Three layers keep us safely under both: (1) a short-TTL **response cache** keyed by normalized query, so a typing session's repeated prefixes and popular areas collapse to few upstream calls; (2) an outbound **per-second token bucket**, kept below the provider's rate ceiling and stored in Postgres (`geocoder_throttle`, one row, updated under a row lock) so it is shared by every worker and replica rather than multiplied by them; (3) a rolling **daily budget**, set clearly below the provider's daily cap and tallied in hourly buckets over a window slightly longer than a day — assuming the worst case that the daily reset is rolling, not fixed. The hourly-tally table (`geocoder_usage`) doubles as a usage log for capacity planning. On any limit, `/places/search` returns `503` with an `error` code (`rate_limited` / `quota_exhausted` / `unavailable`) and the picker degrades quietly.

---

## State-transition → endpoint matrix

Every state-machine transition, its route, and its side effects — including creation (`∅ → …`, i.e. no prior state) and the conversation's message-posting self-loop, listed for completeness (that self-loop is activity *within* the `active` state, not a state change). (Cross-check: each transition appears exactly once.)

| Entity | Transition | Endpoint | Side effects |
|--------|-----------|----------|--------------|
| solid | `∅ → open` (created) | `POST /solids` | new ask; starts `open` |
| solid | `open → in_progress` | `POST /bids/{id}/choose` | bid → `chosen`; set `chosen_bid_id`; create conversation |
| solid | `in_progress → open` (fall-through) | `POST /solids/{id}/reopen` | chosen bid → `canceled_by_asker`; clear `chosen_bid_id`; archive conversation |
| solid | `in_progress → open` (bidder bails) | `POST /bids/{id}/withdraw` | bid → `withdrawn_by_bidder`; clear `chosen_bid_id`; archive conversation |
| solid | `in_progress → resolved` | `POST /solids/{id}/resolve` | record `actual_hours`; chosen bid → `fulfilled`; other pending → `ask_resolved_by_another`; set `grace_until` |
| solid | `open`/`in_progress → withdrawn` | `POST /solids/{id}/withdraw` | `withdrawn_reason='asker'`; non-terminal bids → `ask_withdrawn`; archive conversation |
| solid | `open → withdrawn` (expiry) | *sweep job (no endpoint)* | `withdrawn_reason='expired'` past `expires_at`; non-terminal bids → `ask_withdrawn` |
| solid | `open → open` (extend) | `POST /solids/{id}/extend` | push `expires_at`; only within `const_solid_extend_window()`; no status change |
| bid | `∅ → pending` (created) | `POST /solids/{id}/bids` | new bid; starts `pending` |
| bid | `pending → chosen` | `POST /bids/{id}/choose` | (drives solid → `in_progress`) |
| bid | `pending/chosen → withdrawn_by_bidder` | `POST /bids/{id}/withdraw` | `ended_at`; if it was chosen, solid → `open` |
| bid | `chosen → canceled_by_asker` | `POST /solids/{id}/reopen` | `ended_at` |
| bid | `chosen → fulfilled` | `POST /solids/{id}/resolve` | happy-path terminal |
| bid | `pending/chosen → ask_withdrawn` | `POST /solids/{id}/withdraw` | cascade: every non-terminal bid on the solid |
| bid | `pending → ask_resolved_by_another` | `POST /solids/{id}/resolve` | cascade to the non-chosen pending bids |
| conversation | `∅ → active` (created) | `POST /bids/{id}/choose` | born active; anchored to `bid_id` |
| conversation | `active → active` (message posted) | `POST /conversations/{id}/messages` | append `messages` row; bump `last_message_at` |
| conversation | `active → archived` | reopen / withdraw / resolve-grace sweep / **block** | `archived_at` set → read-only |

> **Block cascade.** `POST /users/{id}/block` doesn't introduce new transitions — it *re-triggers* the fall-through / bidder-bail transitions above (`chosen → canceled_by_asker` or `withdrawn_by_bidder`, each dropping its solid to `open` and archiving its conversation) as a cascade over **every** live arrangement between the pair, plus terminating any `pending` bids between them. See *Safety — blocks & reports*.

---

## Deferred / out of scope (this cut)

Consistent with the data-model deferrals:
- **Notifications** — **built (in-app only)**; see *Notifications* above. Email/push delivery is deferred; the persisted-row model is the seam a later email target would read from.
- **Invites** — the invite-only launch needs an `invites` table and an `invite_code` on `POST /auth/signup`, plus invite issuance/redemption endpoints; to be specced with the auth build.
- **Realtime message transport (WebSocket/SSE push)** — **decided against for now** (2026-07-14). Threads poll via REST every 4 s (`conversation.html`), so a message reaches the other party in ≤4 s — ample for a *coordination* channel (arranging a favor), not a live chat. Push would cut that to "instant" and reduce load at high concurrency, but costs a whole new transport (ASGI server, Channels/raw ASGI, a Redis channel layer, connection auth + reconnect/backoff, a long-lived-connection deploy story) and a new failure mode, all against this app's server-rendered, no-JS-lean posture. Cheap knobs exist first if latency ever matters (lower the 4 s interval; back off when the tab is hidden). **Revisit only on evidence** — metrics showing sustained, genuinely live back-and-forth in threads (many messages/minute). Push wouldn't change any routes above.
- **Moderation API** — user-facing blocks/reports are **built** (see *Safety — blocks & reports*); the moderator side runs through **Django admin** this cut. Triage is the "Unhandled" report queue + a mark-handled action; enforcement uses admin actions that reuse the app's cascades — **suspend user** (withdraw their asks, retract their bids, revoke sessions), **withdraw solid** (close bids + archive thread), **retract bid** (release the solid to open if chosen) — so raw column edits aren't needed. A dedicated moderation API/console is later work.
