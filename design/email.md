# Email: verified addresses and password reset

**Status: built** (`core/emails.py`, views in `core/views.py`, tests in
`core/tests/test_email.py`). The provider side is set up as described in `deployment.md` → Email.
Where the build differs from the first draft, this doc has been updated to match.

## Scope

1. **Add and verify an email** (optional, from the Account page).
2. **Password reset by email.** The email also includes the **username**, so it doubles as
   "forgot my username".
3. **Change email**, and a notice to the old address when it changes.

Out of scope for now: email notifications, signing in with an email, removing an email (add it
later if asked for; for now an address can only be replaced).

## Rules

- **One verified email per account** (decided; see `data-model.md`, Decisions). Only a
  *verified* address is unique. An unconfirmed address is *pending* and blocks no one.
- **Adding or changing an email requires the current password.** Otherwise someone with a
  hijacked session could add their own address and then reset the password: a full takeover.
- **The old address keeps working until the new one is confirmed.**
- **Addresses are compared case-insensitively**, with no other normalization: Gmail dots and
  `+tags` count as different addresses.
- **Nothing reveals whether an address or username has an account.**
  - Reset always answers "If that matches an account with a verified email, we've sent a link."
  - Adding an address that already belongs to another account shows the usual "check your
    inbox", but sends nothing.

## Data model

There is no new table. On `users`:

| Column | Meaning |
|---|---|
| `email` (existing, UNIQUE) | the **verified** address only; NULL = none |
| `email_verified_at` (existing) | when it was confirmed |
| `pending_email` (new) | the address awaiting confirmation; not unique |
| `pending_email_sent_at` (new) | last verification send, for the resend cooldown |
| `password_reset_sent_at` (new) | last reset send, for the reset cooldown |

**Migration:**
- Add the three columns.
- Any existing `email` without `email_verified_at` moves to `pending_email`. Prod accounts most
  likely have no email at all.
- `email` keeps its plain UNIQUE: since it now holds only verified addresses, that *is* "unique
  among verified".

## Tokens

Both kinds are **stateless**: signed with `SECRET_KEY`, no table, no cleanup job.

- **Verification:** `django.core.signing` over `(user id, pending_email)`, valid for
  `EMAIL_VERIFY_MAX_AGE`. It works only while it matches the user's current `pending_email`, so
  a newer request, or a confirmation, kills older links. Confirming:
  - locks the user row and sets `email` + `email_verified_at`;
  - clears `pending_email`;
  - if another account verified the address in the meantime, the UNIQUE constraint rejects it
    and we show "That address is already in use".
- **Following a verification link** confirms on `GET`. It needs no login, and nothing outside
  Cloudflare Access can reach it, so a mail scanner prefetching links can't trigger it.
- **Reset:** Django's built-in `PasswordResetTokenGenerator`, valid for
  `PASSWORD_RESET_TIMEOUT`. It is **single-use** by construction: it covers the password hash,
  so it dies once the password changes, and it also dies on the next login.
  - After a reset, **all of the user's sessions are deleted**, as with logging out everywhere.
  - Deactivated users can't reset.

## Sending

- **`django-anymail`** with its Postmark backend when `POSTMARK_SERVER_TOKEN` is set, otherwise
  Django's console backend (dev; tests use `locmem` automatically).
- Swapping provider later = a new backend setting and new DNS records.
- **Synchronous**, inside the request: a Postmark API call takes a fraction of a second, and our
  volume doesn't justify a queue.
- **From:** `Solid <hello@wesolid.co>`. **Plain text only**: short messages, and mail clients
  make the links clickable.
- **Links are built from a `SITE_ORIGIN` setting** (`https://wesolid.co`), never from the
  request's Host header, so a forged Host can't poison a reset link.
- **When a send fails** (Postmark down, or the Free plan's monthly cap is reached):
  - we catch the error and log it; there's no 500 error page, and the cooldown isn't started;
  - adding an email shows "We couldn't send the email right now. Please try again later.";
  - a reset request shows its usual answer, which already says to try again later if nothing
    arrives. Saying it failed would reveal that the account exists.
- **Cooldowns** (`EMAIL_VERIFY_RESEND_COOLDOWN`, `PASSWORD_RESET_COOLDOWN`):
  - per user, stored in the columns above, so they hold across gunicorn workers without Redis;
  - they cap how much one person can spend of the monthly quota or flood an inbox;
  - inside a cooldown, reset still shows its usual answer (no hint) and sends nothing.

## Screens

| Where | What |
|---|---|
| Account page | Email section: verified address; or "pending: x — resend / change"; or "Add an email so you can reset your password" |
| `me/email/` | form: new address + current password → sends verification |
| `email/verify/<token>/` | confirms, then redirects to Account with a message |
| Login page | "Forgot your password or username?" link |
| `password-reset/` | form: username **or** email → sends reset email (always the same answer) |
| `password-reset/<uid>/<token>/` | new password + confirm, show/hide toggle, the usual password rules |

**Emails:** verify address · reset password (includes the username) · "your email was changed"
(to the old address, if there was one).

## Ops

- `POSTMARK_SERVER_TOKEN` is added to **`solid-web`** by hand in Render (the cron jobs don't send
  mail). It is also declared `sync: false` in `render.yaml` for completeness.
- `SITE_ORIGIN` goes in `render.yaml` (not secret).

## Decided (2026-12-01)

- **Lifetimes and cooldowns:** `EMAIL_VERIFY_MAX_AGE`, `PASSWORD_RESET_TIMEOUT` (a Django
  setting), `EMAIL_VERIFY_RESEND_COOLDOWN` and `PASSWORD_RESET_COOLDOWN` in `core/emails.py` and
  `config/settings.py`. The cooldown also applies across addresses, so alternating between two
  addresses can't flood either one.
- **From `hello@wesolid.co`**, with replies forwarded to the owner's inbox by Cloudflare Email
  Routing. The change-of-address notice asks the recipient to reply if they didn't make the
  change.
- **The welcome page** has a one-line tip to add an email, as well as the Account page.

Known limit: the per-user cooldown doesn't stop one person requesting resets for many different
usernames. Behind Cloudflare Access only invited testers can reach the form, so that's acceptable
for the beta; add a per-IP limit before opening signups.
