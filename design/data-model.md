# Data model

PostgreSQL schema for the Solid app. Written as annotated DDL **sketches** — types, keys, constraints, and indexes are indicative, not migration-ready. The goal is to pin down entities, relationships, and the rules the API must enforce.

Extensions assumed: `pgcrypto` (or `uuid-ossp`) for UUIDs, `citext` for case-insensitive email (the app lowercases emails on write instead), `postgis` for geospatial search.

---

## Conventions

- Primary keys are `uuid` (`gen_random_uuid()`), so IDs are non-enumerable — no leaking counts or letting anyone walk the ID space (a mild safety win for an 18+ app).
- Every table has `created_at timestamptz not null default now()`; mutable tables also carry `updated_at`, **except** where a purpose-specific timestamp already tracks change (`sessions.last_seen_at`; `conversations.last_message_at`/`archived_at`).
- **Users are soft-deleted** (`deactivated_at`), never hard-deleted — so foreign keys into `users` are `RESTRICT` (the default `NO ACTION`). The sole exception is `sessions.user_id` (`ON DELETE CASCADE`), since sessions are pure derived auth state, safe to purge with an account.
- Timestamps are `timestamptz` (store UTC).
- Money never appears in this schema — by design (hard product constraint).

---

## Enums

```sql
CREATE TYPE solid_status      AS ENUM ('open', 'in_progress', 'resolved', 'withdrawn');
CREATE TYPE location_mode     AS ENUM ('remote', 'preferred', 'required');
CREATE TYPE bid_status        AS ENUM (
  'pending', 'chosen',                                    -- active
  'fulfilled',                                            -- terminal, happy path (solid resolved with this bid)
  'withdrawn_by_bidder', 'canceled_by_asker',             -- terminal, ended before resolution
  'ask_withdrawn', 'ask_resolved_by_another',             -- terminal via the parent solid: withdrawn, or resolved with a different bidder
  'removed_by_admin'                                      -- terminal, direct moderator takedown of this bid
);
CREATE TYPE place_granularity AS ENUM ('neighborhood', 'locality', 'region');
CREATE TYPE withdrawn_reason  AS ENUM ('asker', 'expired', 'moderator');      -- why a solid was withdrawn
```

- **`solid_status`** — the ask's lifecycle (a *solid* **is** the ask, so there's no separate "ask status"). `resolved` and `withdrawn` are terminal.
- **`location_mode`** — `remote` (default, no place), or in-person where a place is `preferred` or `required`. `preferred` means in-person is preferred but **remote is acceptable**, so the feed treats `preferred` as *remote-eligible* (surfaced to distant/home-less searchers who include remote, alongside pure `remote`); only `required` is in-person-only.
- **`bid_status`** — lifecycle of one `(solid, bidder)` pair. Active: `pending` → `chosen`. Terminal: `fulfilled` (chosen bid whose solid resolved — happy path), `withdrawn_by_bidder` (bidder backed out), `canceled_by_asker` (asker released the chosen bidder on fall-through), `ask_withdrawn` (asker withdrew the whole solid), `ask_resolved_by_another` (solid resolved with a *different* bidder), `removed_by_admin` (a moderator retracted this specific bid — see Safety). Every terminal row keeps its `UNIQUE(solid_id, bidder_id)` slot, so a bidder never re-bids the same solid.
- **`place_granularity`** — how coarse a chosen place is; drives the non-blocking "want to narrow it?" nudge (fires when coarser than `neighborhood`) and the coarse↔precise public/private split.
- **`withdrawn_reason`** — why a solid was withdrawn: by the `asker` (deliberate), `expired` (auto-withdrawn past `expires_at`), or `moderator` (admin takedown — see Safety), so history and moderation can distinguish them. Only the owner is shown the `moderator` provenance; others see a generic "withdrawn."

---

## Policy constants

Durations that policy depends on are defined **once**, as `IMMUTABLE` functions, so DDL defaults and application logic reference a single source of truth instead of restating magic numbers in prose or comments (which drift). If any should become ops-tunable at runtime rather than fixed policy, promote it to a one-row `policy` config table instead.

```sql
CREATE FUNCTION const_session_absolute_ttl()   RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '90 days'  $$;  -- hard session cap
CREATE FUNCTION const_session_idle_remember()  RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '14 days'  $$;  -- idle window, "remember me"
CREATE FUNCTION const_session_idle_default()   RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '12 hours' $$;  -- idle window, otherwise
CREATE FUNCTION const_session_renew_throttle() RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '1 hour'   $$;  -- min gap between sliding renewal writes
CREATE FUNCTION const_conversation_grace()     RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '2 days'   $$;  -- post-resolve read-only grace
CREATE FUNCTION const_solid_default_expiry()   RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '30 days'  $$;  -- default ask lifetime
CREATE FUNCTION const_solid_extend_window()    RETURNS interval IMMUTABLE LANGUAGE sql AS $$ SELECT interval '7 days'   $$;  -- how close to expiry before the owner can extend
```

Referenced by `sessions` (idle/absolute expiry, renewal throttle), `conversations.grace_until`, and `solids.expires_at` (default lifetime).

---

## `users`

Authenticated account + minimal profile. Splits location into a **private precise** point (for matching) and a **public coarse** label (for display).

```sql
CREATE TABLE users (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name               text        NOT NULL,          -- display name, shown to others
  username           text        NOT NULL UNIQUE     -- PRIVATE sign-in handle, immutable; never shown to others
                     CHECK (username ~ '^[a-z0-9]+$'),   -- lowercase letters + digits only (length bounded by USERNAME_MIN/MAX_LENGTH)
  email              citext      UNIQUE,             -- OPTIONAL: not collected at signup; added later (flow deferred).
                                                     -- UNIQUE among non-null values; NULL = no email on file
                                                     -- holds only the VERIFIED address, so UNIQUE = one verified
                                                     -- email per account (see Decisions; design/email.md)
  email_verified_at  timestamptz,                   -- null until verified
  pending_email      citext,                        -- awaiting confirmation; NOT unique (blocks no one)
  pending_email_sent_at   timestamptz,              -- last verification send (resend cooldown)
  password_reset_sent_at  timestamptz,              -- last reset send (reset cooldown)
  password_hash      text        NOT NULL,          -- argon2id / bcrypt

  -- (No LinkedIn URL: dropped 2026-09-30 — unverifiable, so it lent impersonators borrowed
  --  credibility and could expose an employer; revisit only with LinkedIn-attested verification.)

  -- Location: PRIVATE precise (matching) vs PUBLIC coarse (display)
  home_point         geography(Point, 4326),         -- PRIVATE: precise coords, never surfaced
  home_place_name    text,                           -- PRIVATE: e.g. "Midtown East"
  home_granularity   place_granularity,
  home_label         text,                           -- PUBLIC: coarse, e.g. "Greater NYC"
                                                      -- (auto-derived from home_point's coarser parent)

  -- Prerequisites of use (18+ app, no money). DOB is validated at signup, then minimized: we keep only
  -- the birth year (coarse) + proof the 18+ check passed; the exact date is never stored.
  birth_year         smallint    NOT NULL,           -- coarse; exact DOB discarded after the signup age check
  adult_verified_at  timestamptz NOT NULL,           -- 18+ confirmed at signup
  no_money_agreed_at timestamptz NOT NULL,           -- non-null = agreed at signup

  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  deactivated_at     timestamptz                     -- soft-off for safety/records; excluded from feed & search
);

CREATE INDEX users_home_gix ON users USING GIST (home_point);
```

Notes:
- **All location fields are nullable** — the spec makes home location optional. But proximity *search* only works for a user who has supplied `home_point`; the API nudges them to add it when they search.
- `home_label` is **derived** from the precise point (pick "Midtown East" → we display "Greater NYC"), guaranteeing the public value is genuinely coarser. A user may broaden it further but not make it more precise than the derivation.
- Age gate: signup collects a **self-reported date of birth** and validates 18+ precisely in the app (a CHECK can't, since "age ≥ 18" isn't an immutable expression), then **minimizes** — it persists only `birth_year` + `adult_verified_at` and discards the exact date. Rationale: age only ever increases, so a verified adult never needs re-checking; nothing needs to display a birthdate; and a full DOB is low-entropy, sensitive PII best not retained (hashing it would be pointless — one-way, and ~36k candidates brute-force instantly). Optional stronger verification (ID/selfie) is a plausible later trust feature and would bring its own verified-attribute storage.

---

## `sessions`

Server-side sessions backing cookie auth. One row per active login; deleting a row = instant revocation (voluntary logout or a ban).

```sql
CREATE TABLE sessions (
  id                  uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id             uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash          text        NOT NULL UNIQUE,    -- store a HASH of the cookie token, never the raw value
  created_at          timestamptz NOT NULL DEFAULT now(),
  last_seen_at        timestamptz NOT NULL DEFAULT now(),
  expires_at          timestamptz NOT NULL,           -- IDLE expiry; app sets = now() + const_session_idle_*(); slides forward
  absolute_expires_at timestamptz NOT NULL DEFAULT (now() + const_session_absolute_ttl()),  -- hard cap; never extended
  persistent          boolean     NOT NULL,           -- "remember me": true → 14d idle window, false → 12h
  user_agent          text,
  ip                  inet,
  revoked_at          timestamptz                     -- soft-revoke instead of delete, for audit
);

CREATE INDEX sessions_user_idx    ON sessions(user_id);
CREATE INDEX sessions_expires_idx ON sessions(expires_at);
```

- The cookie carries a random token; we store only `token_hash` (e.g. SHA-256), so a DB leak doesn't hand over live sessions.
- Revocation: `DELETE` (or set `revoked_at`) by `id` (one device) or `user_id` (all devices — the ban case).
- A sweep job removes expired rows. Could move to Redis later without schema changes elsewhere.

**Session lifetime policy:**
- **Validity** (checked each request): `revoked_at IS NULL AND now() < expires_at AND now() < absolute_expires_at`.
- **Two timeouts:** `expires_at` is a **sliding idle** expiry — `now() + const_session_idle_remember()` for a "remember me" session, `const_session_idle_default()` otherwise; `absolute_expires_at` is the **hard cap** (`created_at + const_session_absolute_ttl()`), never extended, bounding a stolen cookie's lifetime even if it keeps being used.
- **Sliding renewal, cheaply:** on activity push `expires_at` + `last_seen_at` forward by the idle window — but only *write* when more than `const_session_renew_throttle()` has elapsed since `last_seen_at`, so it's a read per request and a bounded write rate.
- **"Remember me":** unchecked → `persistent = false`, a browser-session cookie (no `Max-Age`) + the `const_session_idle_default()` window; checked → `persistent = true`, a persistent cookie + `const_session_idle_remember()`. Both stay bounded by the absolute cap.
- **Rotation:** issue a fresh `id`/`token_hash` on login (defeats session fixation) and on password change — where we also revoke the user's *other* sessions (`WHERE user_id = $1 AND id <> :current`), so a password change boots any attacker.
- **Step-up re-auth:** the most sensitive actions (change password, deactivate account) require re-entering the password even within a valid session.

> **Implemented** as a **custom Django session engine** (`core.sessions`) over Django's DB backend, not a hand-rolled table — the concrete table is `core_session`. Mapping to the sketch above: the primary key stores the **hashed** key (this doc's `token_hash`), `expire_date` is the sliding idle expiry (`expires_at`), plus `absolute_expires_at`, `persistent`, `last_seen_at`, `ip`, `user_agent`, and a nullable `user` FK. Revocation is a **row DELETE** (per-device or `WHERE user_id`) rather than `revoked_at`. The idle slide + `ip`/UA capture live in `SessionActivityMiddleware`; the hard cap is enforced on every load; `manage.py sweep_sessions` purges expired rows. Durations mirror the `const_session_*` functions in `core/session_policy.py`.

---

## `solids`

An ask. One continuous time block, one owner. Its location is independent of the asker's home.

```sql
CREATE TABLE solids (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  asker_id              uuid NOT NULL REFERENCES users(id),
  description           text NOT NULL,
  size_hours            smallint CHECK (size_hours >= 1),  -- optional estimate, whole person-hours

  -- STARTING location of the favor — where the helper shows up to begin (a ride's pickup, not its
  -- destination); this is the point proximity search measures from. Independent of the asker's home;
  -- defaults from it in the UI, overridable.
  location_mode         location_mode NOT NULL DEFAULT 'remote',
  location_point        geography(Point, 4326),       -- PRIVATE precise; used for distance; null when remote
  location_label        text,                         -- PUBLIC coarse label shown in feed; null when remote
  location_granularity  place_granularity,
  location_precise_note text,                         -- PRIVATE: address/buzzer; asker-only until they share it

  expires_at            timestamptz DEFAULT (now() + const_solid_default_expiry()),  -- default lifetime; ask drops from feed after this

  status                solid_status NOT NULL DEFAULT 'open',
  chosen_bid_id         uuid REFERENCES bids(id),     -- set when in_progress (nullable FK, added after bids)
  actual_hours          smallint CHECK (actual_hours >= 1),  -- whole hours, recorded by asker immediately before resolving

  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  resolved_at           timestamptz,
  withdrawn_at          timestamptz,
  withdrawn_reason      withdrawn_reason,             -- 'asker' or 'expired' (set at withdrawal)

  -- A remote solid has no place; an in-person one must have coords + a public label.
  CONSTRAINT loc_shape CHECK (
    (location_mode = 'remote'  AND location_point IS NULL AND location_label IS NULL) OR
    (location_mode <> 'remote' AND location_point IS NOT NULL AND location_label IS NOT NULL)
  ),
  -- Actual hours are required exactly at resolution.
  CONSTRAINT resolved_hours CHECK (status <> 'resolved' OR actual_hours IS NOT NULL)
);

-- Feed/search: only open solids are browsable. Partial indexes keep them lean at scale.
CREATE INDEX solids_open_geo_gix    ON solids USING GIST (location_point) WHERE status = 'open';
CREATE INDEX solids_open_size_idx   ON solids (size_hours)                WHERE status = 'open';
CREATE INDEX solids_open_recent_idx ON solids (created_at DESC)           WHERE status = 'open';
CREATE INDEX solids_asker_idx       ON solids (asker_id);
```

State-machine rules the API enforces (not all expressible as static constraints):
- `open ⇄ in_progress` (pick a bid / fell through), `in_progress → resolved`, `open|in_progress → withdrawn`.
- `resolved` and `withdrawn` are terminal — reject any transition out of them.
- Setting `chosen_bid_id` ⇒ `status = in_progress`; clearing it (fell through) ⇒ back to `open`, and the released bid becomes **`canceled_by_asker`** (terminal — that bidder can't re-bid; the asker picks a *different* bidder or waits for new ones).
- **Expiry:** an `open` solid past its `expires_at` is auto-withdrawn by a sweep (`status = withdrawn`, `withdrawn_reason = 'expired'`) — the spec's "deadline passed." Only `open` solids expire this way; an `in_progress` solid is left alone (its parties coordinate timing in chat). Expired solids stay in the owner's history and are removed only from the public feed.
- **Location = start:** the solid's location is its **starting point** — where the helper must be to begin (a ride's pickup, not the drop-off). It's what proximity search measures against; a destination, if any, lives in `description`/`location_precise_note`, not a second geocoded field.
- **Privacy:** `location_point` and `location_precise_note` are server-side only. The feed exposes `location_label` (coarse) and a computed distance; precise detail is shown only to the asker, who shares it with the chosen helper deliberately by posting it into the conversation (`share-location`) — choosing a bid does not reveal it.

---

## `bids`

Willingness to fulfill an open solid. At most one per (solid, bidder) — and because an ended bid keeps its row in a terminal status, the unique constraint also enforces **no re-bidding**, however the bid ended.

```sql
CREATE TABLE bids (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  solid_id     uuid NOT NULL REFERENCES solids(id) ON DELETE CASCADE,
  bidder_id    uuid NOT NULL REFERENCES users(id),
  note         text,                               -- optional short pitch (may be empty)
  status       bid_status NOT NULL DEFAULT 'pending',
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  ended_at     timestamptz,                          -- when it reached a terminal status

  CONSTRAINT one_bid_per_user UNIQUE (solid_id, bidder_id)
);

CREATE INDEX bids_bidder_idx ON bids(bidder_id);
```

Rules enforced by the API (cross-table, so not static constraints):
- A user cannot bid on their **own** solid (`bidder_id <> solids.asker_id`).
- Bids can only be placed while the solid is `open`.
- **Choose:** the picked bid → `chosen`, solid → `in_progress`, `solids.chosen_bid_id` set.
- **Bidder backs out** (while `pending` or `chosen`) → `withdrawn_by_bidder`; if it was the chosen bid, the solid falls back to `open`.
- **Fall-through** (asker sends an `in_progress` solid back to `open`) → chosen bid → `canceled_by_asker`, `chosen_bid_id` cleared, solid → `open`. Other never-chosen bids stay `pending` and remain pickable.
- **Resolve** (happy path) → chosen bid → `fulfilled`; every other still-`pending` bid on that solid → `ask_resolved_by_another`.
- **Ask withdrawn** (asker withdraws the whole solid) → every non-terminal bid on it → `ask_withdrawn`.
- All terminal statuses keep the `(solid_id, bidder_id)` row, so `UNIQUE` blocks any re-bid regardless of how the bid ended.

> `solids.chosen_bid_id` and `bids.solid_id` form a benign cycle; `chosen_bid_id` is a nullable FK added after both tables exist.

---

## `conversations` & `messages`

One thread **per chosen bid** — created when a bid is chosen (solid → `in_progress`, the messaging unlock rule). Two participants: the asker and the chosen helper (the bid's bidder). Because a solid can cycle through helpers via fall-through, it may accumulate several threads over time — one per chosen-bid stint — though only one is ever active. After the solid resolves, the winning thread stays active through a short grace window, then archives read-only.

```sql
CREATE TABLE conversations (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  bid_id              uuid NOT NULL UNIQUE REFERENCES bids(id),  -- the chosen bid this thread arranges (each bid → 0 or 1 conversation)
  solid_id            uuid NOT NULL REFERENCES solids(id) ON DELETE CASCADE,  -- denormalized from the bid; NOT unique (a solid may cycle through helpers)
  asker_id            uuid NOT NULL REFERENCES users(id),        -- = solid.asker (denormalized participant)
  helper_id           uuid NOT NULL REFERENCES users(id),        -- = bid.bidder, the chosen helper
  opened_at           timestamptz NOT NULL DEFAULT now(),
  grace_until         timestamptz,                          -- set at resolution = resolved_at + const_conversation_grace()
  archived_at         timestamptz,                          -- read-only once set (fall-through, or grace window elapsed)
  last_message_at     timestamptz,                          -- inbox sort key
  asker_last_read_at  timestamptz,                          -- unread badges
  helper_last_read_at timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  sender_id       uuid NOT NULL REFERENCES users(id),
  body            text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX conversations_asker_idx  ON conversations(asker_id);
CREATE INDEX conversations_helper_idx ON conversations(helper_id);
CREATE INDEX conversations_inbox_idx  ON conversations(last_message_at DESC);
CREATE INDEX messages_thread_idx      ON messages(conversation_id, created_at);
```

- **Unlock:** a row is created when the asker chooses a bid (solid → `in_progress`), anchored to that bid via `bid_id`. Open solids and un-chosen bids have no conversation — reinforcing the unlock rule.
- **Denormalized, immutably:** `solid_id`, `asker_id`, `helper_id` are copied from the bid at creation and never change (a bid's solid/bidder and a solid's asker are all fixed), so there's no sync risk — they exist only to keep inbox/participant queries join-free.
- **Read-only:** posting is allowed while `archived_at IS NULL AND (grace_until IS NULL OR now() <= grace_until)`. `archived_at` is set two ways: immediately on **fall-through** (the arrangement is off; the bid becomes `canceled_by_asker`), or by the post-resolve sweep once `grace_until` passes (grace window = `const_conversation_grace()`). The API rejects new messages afterward. (Static mockups convey the window in copy since they can't show a timer.)
- **Inbox:** a user's threads = `conversations WHERE asker_id = me OR helper_id = me`, ordered by `last_message_at`; unread = `last_message_at > my_last_read_at`.
- Transport is REST (poll for new messages). WebSocket/SSE push was considered and decided against for now (see `api-routes.md` → Deferred → Realtime); adopting it later wouldn't change these tables.

---

## Safety: blocks & reports

Safety is a first-class concern (18+, real-world meetings). The launch is **invite-only** — a vouched-for member base shrinks the early abuse surface — but blocking and reporting **ship with it**: an invite tree limits *who* gets in, not what they do once inside.

### `user_blocks`

```sql
CREATE TABLE user_blocks (
  blocker_id uuid NOT NULL REFERENCES users(id),
  blocked_id uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (blocker_id, blocked_id),
  CONSTRAINT no_self_block CHECK (blocker_id <> blocked_id)
);

CREATE INDEX user_blocks_blocked_idx ON user_blocks(blocked_id);  -- reverse "who blocked me" lookups
```

- **Silent:** the blocked user is never notified; blocked content and actions simply disappear or `404`.
- **Symmetric enforcement:** a block is *stored* one-directionally (who initiated it) but *enforced* both ways. Two users a, b are **walled** when a row `(a,b)` **or** `(b,a)` exists. While walled: neither sees the other's open solids in feed/search, `GET /solids/{id}` between them `404`s (existence-hiding), and neither can bid on the other's solids.
- **A block severs *every* live arrangement between the pair.** Because the point of a block is to *stop contact now*, the cascade ends **all** non-terminal bids between the two users, in **both** roles — a pair can hold several live threads at once (each user may be asker on one solid and helper on another, or cycle through helper stints), and the block terminates **all** of them, not just one. Each affected bid reuses an existing terminal state keyed to the **blocker's role** in *that* bid:
  - blocker is the solid's **asker** → the other party's bid → `canceled_by_asker`;
  - blocker is the **bidder** → their own bid → `withdrawn_by_bidder`.
  Every **`chosen`** bid so terminated additionally drops its solid back to `open` and **archives its conversation** (read-only), exactly like a fall-through / bidder-bail; a **`pending`** bid just terminates. So all shared conversations end at once. Resolved solids and already-terminal bids are untouched, so each side's history and stats are preserved — same principle as the deactivation cascade.
- **Unblock** (`DELETE` the row) restores *visibility going forward* but does **not** resurrect severed arrangements — those are terminal; the pair would bid fresh.

### `reports`

A report is always **against a person** (`reported_user_id`, non-null), optionally carrying the **artifact** that prompted it as nullable context FKs. No polymorphic target — every reference is a real, queryable foreign key.

```sql
CREATE TYPE report_reason AS ENUM (
  'harassment', 'spam', 'inappropriate',
  'impersonation',                           -- passing yourself off as another (real) person
  'payment_solicitation', 'payment_offer',   -- money in either direction violates the no-money rule
  'safety', 'other'
);

CREATE TABLE reports (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reporter_id      uuid NOT NULL REFERENCES users(id),
  reported_user_id uuid NOT NULL REFERENCES users(id),   -- the subject; the artifact's owner
  solid_id         uuid REFERENCES solids(id),           -- optional context
  bid_id           uuid REFERENCES bids(id),             -- optional context
  message_id       uuid REFERENCES messages(id),         -- optional context
  reason           report_reason NOT NULL,
  details          text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  handled_at       timestamptz,                          -- null = still open in the queue
  handled_by       uuid REFERENCES users(id),            -- moderator who actioned it
  CONSTRAINT no_self_report CHECK (reporter_id <> reported_user_id)
);

CREATE INDEX reports_open_idx    ON reports (created_at) WHERE handled_at IS NULL;   -- moderation queue
CREATE INDEX reports_subject_idx ON reports (reported_user_id);                      -- prior reports on a user
CREATE INDEX reports_solid_idx   ON reports (solid_id) WHERE solid_id IS NOT NULL;   -- reports touching a solid
```

- **`reported_user_id` is authoritative but denormalized:** it equals the owner of whatever artifact is attached (`solid.asker` / `bid.bidder` / `message.sender`), stored explicitly so moderation is join-free and the report still names its subject even if the underlying solid/bid is later withdrawn or gone. With no artifact attached (a report straight from a profile), it's the only pointer.
- **At most one context artifact** is set — the surface the report came from. Enforced by the API, not a DB CHECK, so a later refinement could also stamp a message report's `solid_id` for convenience without a migration.
- **One open report per (reporter, target):** the API blocks a second filing while the reporter's earlier report on the same artifact (or same person, artifact-less) is still unhandled, so one user can't flood the queue; the report affordance shows a "Reported — under review" state instead. A *handled* report doesn't block a fresh one if the behavior recurs. (Application-enforced, not a DB constraint — an unhandled report has `handled_at IS NULL`.)
- **Money is a first-class reason in both directions** (`payment_solicitation` = asking for money, `payment_offer` = offering it) because "no money changes hands" is a hard product constraint — either is a distinct violation, not generic "inappropriate."
- **Triage is admin-side** this cut: reports land in the queue (`handled_at IS NULL`) and are worked through Django admin (`handled_at`/`handled_by` recorded on action). No public moderation API; moderator actions reuse existing mechanisms via **admin actions that run the app's cascades** — suspend user, withdraw solid, retract bid — plus object-level buttons on the report change page. **Suspension is reversible:** a matching *reactivate* action (and report-page button) re-enables login and clears `deactivated_at`, preserving the invariant `deactivated_at IS NOT NULL ⟺ is_active = false`; it restores the account going forward only — the suspension cascade is one-way, so previously withdrawn asks / retracted bids stay terminal. To keep that pairing from being broken by hand, `is_active` and `deactivated_at` are read-only on the user change form (mutated only through the suspend/reactivate actions). Moderator takedowns carry distinct provenance (`solids.withdrawn_reason = 'moderator'`, `bids.status = 'removed_by_admin'`), surfaced only to the affected owner. The removed item's **user text is suppressed everywhere in the UI** (a neutral stub replaces a removed ask's `description`; a removed bid's `note` is hidden and the bid drops off the asker's list) — the original stays in the row for admin/audit only, never hard-deleted.
- Blocking and reporting are **independent** (either without the other), though the report flow offers a "block them too" convenience.

> **Implemented** as `core.models.UserBlock` and `core.models.Report` (migration `0011`). Enforcement: `core.views._walled_user_ids` (symmetric) filters the feed, `solid_detail`, and `place_bid`; the block cascade lives in `_apply_block_cascade` / `_terminate_bid_on_block`. Reports post through per-artifact views (`report_user`/`report_solid`/`report_bid`/`report_message`) sharing `_handle_report`, and are triaged in Django admin (`ReportAdmin`, with a "mark handled" action). `report_reason` is the `ReportReason` text-choices enum.

---

## Notifications

In-app only (no email/push this cut). One row per recipient per event; like `reports`, a typed row with **nullable context FKs** (no polymorphism). Copy, icon, and deep-link are **derived from `type` at render time** — nothing denormalized — so wording edits and admin content-suppression apply retroactively.

```sql
CREATE TYPE notification_type AS ENUM (
  'bid_placed', 'bid_chosen', 'solid_fulfilled',
  'ask_withdrawn', 'ask_reopened', 'bid_withdrawn');

CREATE TABLE notifications (
  id            uuid PRIMARY KEY,
  recipient_id  uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,  -- derived state, like sessions
  actor_id      uuid REFERENCES users(id) ON DELETE SET NULL,          -- the other party (for the "{name}" in copy)
  type          notification_type NOT NULL,
  solid_id      uuid REFERENCES solids(id)        ON DELETE SET NULL,   -- context: a withdrawn solid
  bid_id        uuid REFERENCES bids(id)          ON DELETE SET NULL,   -- doesn't take the notice with it;
  conversation_id uuid REFERENCES conversations(id) ON DELETE SET NULL,-- the copy stands, the link degrades
  read_at       timestamptz,                                           -- null = unread (drives the badge)
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON notifications (recipient_id, created_at DESC);          -- the list page
CREATE INDEX notifications_unread_idx ON notifications (recipient_id)   -- the badge count
  WHERE read_at IS NULL;                                                -- partial: only unread
```

- **Emitted from user-action views only** (`place_bid`/`choose_bid`/`resolve_solid`/`withdraw_solid`/`reopen_solid`/`withdraw_bid`), never the shared `_apply_*` helpers — so the block cascade and moderator/deactivation takedowns, which reuse those transitions, stay **silent** by construction. A user never notifies themselves (guarded in `notify()`).
- **We notify on positive/actionable events, never on non-selection:** not-chosen bidders, `resolved-by-another`, and a *pending*-bidder's ask being withdrawn are all silent. Only the **chosen** bidder hears about a withdrawal/reopen.
- **`recipient` CASCADEs** (rows are derived state, like `sessions` — the sole other CASCADE into `users`); context FKs `SET_NULL` so a later removal keeps the notice but drops the dead link.
- **Read = viewed:** loading `GET /me/notifications` marks all unread read (visiting is the ack); no per-row read endpoint this cut.

> **Implemented** as `core.models.Notification` + `NotificationType` (migration `0014`). Per-type copy lives in `_NOTIFICATION_TEMPLATES`, keyed by the enum so it can't drift (a totality test asserts full coverage; there is deliberately no fallback string). The unread badge is a context processor (`core.context_processors.notifications`) rendered in `base.html`.

---

## Derived: solid history & stats

The per-user history (spec's "solid history") is **computed**, not stored — no counters to drift. Examples:

```sql
-- Solids this user COMPLETED for others (their bid was fulfilled):
SELECT count(*), coalesce(sum(s.actual_hours), 0)
FROM bids b
JOIN solids s ON s.id = b.solid_id
WHERE b.bidder_id = $1 AND b.status = 'fulfilled';

-- Solids this user ASKED and got resolved:
SELECT count(*), coalesce(sum(s.actual_hours), 0)
FROM solids s
WHERE s.asker_id = $1 AND s.status = 'resolved';

-- This user's live counts:
SELECT status, count(*) FROM solids
WHERE asker_id = $1 AND status IN ('open','in_progress')
GROUP BY status;
```

If profile views ever get hot, these become a materialized view or maintained counters — deferred; correctness-by-query first.

---

## Search strategy (open solids)

Feed search filters open solids by **proximity** and **size**, with remoteness as an independent dimension (matching the mockups).

```sql
-- :point = the searcher's PRIVATE home_point; :radius_m meters; :max_hours; :include_remote bool
SELECT s.id, s.description, s.size_hours, s.location_label,
       CASE WHEN s.location_point IS NOT NULL
            THEN ST_Distance(s.location_point, :point) END AS meters
FROM solids s
WHERE s.status = 'open'
  AND (s.expires_at IS NULL OR s.expires_at > now())
  AND (:max_hours IS NULL OR s.size_hours <= :max_hours)
  AND (
        -- "remote-eligible" = doable from anywhere: pure remote OR preferred-in-person
        -- (in-person preferred, remote acceptable). Only 'required' is in-person-only.
        (:include_remote AND s.location_mode IN ('remote', 'preferred'))
     OR (s.location_point IS NOT NULL AND ST_DWithin(s.location_point, :point, :radius_m))
      )
ORDER BY meters NULLS LAST, s.created_at DESC   -- local (in-person) asks first, remote last
LIMIT :page_size;   -- keyset pagination in practice
```

Scaling notes:
- The feed excludes the caller's **own** asks (those live under "My solids"); distance is `ST_Distance` from the caller's `home_point`, and a caller without a `home_point` gets every open ask unranked plus a nudge to set one.
- The partial GiST index on `location_point WHERE status='open'` keeps proximity fast and small (only open solids are searchable).
- `ST_DWithin` (index-assisted) for the radius; `ST_Distance` only to display/sort the survivors.
- **[implemented]** Keyset paging over `(distance NULLS LAST, created_at DESC, id DESC)` — the `id` tiebreak makes cursor boundaries exact; remote (null-distance) rows page last. No `OFFSET`.
- Distance applies to in-person solids only; the `include_remote` toggle handles remote-eligible asks (`remote` + `preferred`) separately — no ambiguous combined dropdown. A `preferred` ask within radius still shows via proximity regardless of the toggle; the toggle only adds the remote-eligible ones reachable from anywhere.

---

## Decisions & open questions

Resolved during design:
- **Scheduling** → `expires_at` on a solid **defaults** to `const_solid_default_expiry()` from creation, overridable; the ask drops from the feed afterward. UI is date-granularity (no time-of-day). *[applied]*
- **Age gating** → signup validates a self-reported **DOB** for 18+, then **minimizes**: persists only `birth_year` + `adult_verified_at`, discarding the exact date (age only increases; nothing displays a DOB; a full birthdate is low-entropy PII, and hashing it is pointless). Optional ID verification is a possible later trust feature. *[applied]*
- **Safety (`reports`/`user_blocks`)** → **specced to ship with launch** (see *Safety: blocks & reports*). A **block** is a silent, symmetrically-enforced wall that severs *every* live arrangement between the pair (reusing `canceled_by_asker` / `withdrawn_by_bidder` by the blocker's role, archiving all shared conversations). A **report** always names a `reported_user_id` (non-null) plus **nullable context FKs** (`solid_id` / `bid_id` / `message_id`) — no polymorphic target — with `payment_solicitation` a first-class reason (hard no-money constraint). Triage is admin-side (Django admin) for this cut. *[implemented]*
- **Launch gating** → the initial release is **invite-only** (a vouched-for member base is a soft safety layer, *complementing* blocks/reports rather than replacing them). This adds a future signup requirement — an `invites` table and an `invite_code` on `POST /auth/signup` — to be designed when auth is built (not in this cut). *[noted]*
- **Geocoding provider** → **LocationIQ** (OSM-based, free tier) at launch, isolated behind the `/places/search` adapter; migrate to self-hosted **Photon** later for privacy/volume without touching the rest of the API. OSM data requires ODbL attribution. Dev/tests run against a stub of recorded LocationIQ responses (same parser) so the suite never hits the network. *[applied]*
- **Selectable area granularity** → a picked place must be **finer than a US state**: the geocoder excludes region-level results (`state`/`country`/`county`). *[applied]*
- **Precise start address, coarse public label** → a **solid's** start location may be a **street address** (`/places/search?addresses=1`): the precise point is stored in `location_point` and the full address in `location_precise_note`, shown **only to the asker**; everyone else — including the chosen helper — sees just the coarse `location_label` + distance until the asker shares the exact spot into the conversation (`POST /conversations/{id}/share-location`). The bid-choosing view tells the asker that choosing does *not* reveal it. (Tightened from an earlier "revealed to the chosen helper once `in_progress`" rule, for safety.) **Home** location may likewise be an exact address **or** just a neighborhood (`/places/search?addresses=1`): the precise `home_point` is stored but **never shown to anyone** (used only to measure distance to solids); the full pick is kept privately in `home_place_name` and pulled back into the editor, while only the neighborhood-level `home_label` is public. *[applied]*
- **Coarse label granularity** → the public label is **neighborhood-level plus its borough/city** (e.g. "Midtown South, Manhattan"), never coarser than the neighborhood — a borough/city alone ("Manhattan") is too coarse to be useful. The neighborhood name comes from the geocoder's `neighbourhood` field for a street address, or from the picked area's own name when it is itself a neighborhood; a locality pick shows its municipality. *[applied]*
- **Soft delete** → yes, `deactivated_at` on users (deactivated accounts drop from feed/search; hours from solids they helped resolve still count toward the *other* party's history). *[applied]*
- **Bid `note`** → optional; a bid may have an empty note. *[already nullable]*
- **Bid terminal states** → distinct, for bookkeeping: `fulfilled` (happy path), `withdrawn_by_bidder`, `canceled_by_asker` (fall-through release), `ask_withdrawn` (whole solid withdrawn), `ask_resolved_by_another` (solid resolved with someone else). All keep the `(solid, bidder)` row, so no re-bid. *[applied]*
- **Grace-window duration** → fixed at **2 days**, systemwide constant. *[applied]*
- **Expiry behavior** → auto-withdraw `open` solids past `expires_at` (`withdrawn_reason = 'expired'`); `in_progress` solids are exempt. Expired solids stay in the owner's history and leave only the public feed. *[applied]*
- **Expiry UX (extend before, withdraw after)** → an owner can **extend** an `open` ask (resets `expires_at` to `now() + const_solid_default_expiry()`, keeping the same solid + its bids) only while within `const_solid_extend_window()` of expiry — the same window that surfaces an "expiring soon" nudge, so the control stays off uncluttered cards until it's actionable. Once lapsed (past `expires_at`, whether or not the sweep has run yet), extend is no longer offered; the owner can withdraw it and post a new ask. The lapsed-but-unswept limbo is presented as already-expired so behavior never flips on invisible sweep timing. A clone-the-ask "repost" action was considered and removed as clumsy. *[applied]*
- **Session lifetime** → sliding idle expiry (14d "remember me" / 12h otherwise) + hard 90-day absolute cap; hourly-throttled renewal; ID rotation + revoke-other-sessions on password change; step-up re-auth on sensitive actions. Durations centralized as `const_*` SQL constants (see Policy constants). *[applied]*
- **One verified email per account** (decided 2026-11-20; built with email verification +
  password reset, see `email.md`) → a **verified** address belongs to at most one account, so
  "reset the password for this email" always means one account. An address typed but not yet
  confirmed is **pending** and doesn't count toward uniqueness, so nobody can squat someone
  else's address; confirming it makes it yours and drops any other account's pending claim.
  Case-insensitive; **no other normalization** (Gmail dots and `+tags` are distinct addresses).
  Changing address keeps the old one active until the new one is confirmed. Testers who want
  several accounts use `+tags` (`name+one@…`, `name+two@…`), which land in the same inbox; this
  is separate from Cloudflare Access, where one approved email can already sign in to any number
  of Solid accounts. Chosen over shared addresses because unique → shared is a dropped
  constraint, but shared → unique means resolving duplicates.

Still open:
- *(none blocking — ready to draft `api-routes.md`)*
