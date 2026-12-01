# Solid

A web app for asking friends and strangers for a **solid** — a small, non-professional favor.
Django + GeoDjango, PostgreSQL + PostGIS, server-rendered.

See `high_level_spec.txt` for the product spec and `design/` for the data model and API surface.

## Run it with Docker (portable)

```bash
cp .env.example .env
docker compose up --build
```

Before the first `up`, edit `.env` and set three things:

- `DJANGO_SECRET_KEY` — generate one: `python -c "import secrets; print(secrets.token_urlsafe(50))"`
- `POSTGRES_PASSWORD` — any value
- **A geocoder** — `web` refuses to boot without one (see the Geocoding note below): either set a
  real `LOCATIONIQ_API_KEY`, or set `GEOCODER_ALLOW_STUB=1` to run on the recorded stub.

Leave `POSTMARK_SERVER_TOKEN` empty locally: emails (address confirmation, password reset) are then
printed to the `web` log instead of sent. Keep `SITE_ORIGIN=http://localhost:8001` so the links in
them point at this stack.

The app comes up at **http://localhost:8001** (port kept clear of the dev server's 8000). If you
hit `permission denied ... docker.sock`, prefix the `docker` commands with `sudo` or add yourself
to the `docker` group.

The stack is four services:

| Service     | What it does                                                        |
|-------------|---------------------------------------------------------------------|
| `web`       | gunicorn + WhiteNoise (serves the app and its static files)         |
| `db`        | PostGIS (Postgres 16). Data persists in the `pgdata` volume          |
| `redis`     | Shared geocode cache (degrades to a cache miss if it's down)         |
| `scheduler` | supercronic — runs `expire_solids` (every 15 min) + `sweep_sessions` |

Only `web` publishes a host port; `db` and `redis` are reached over the compose network.
Migrations run automatically on `web` startup.

### Create an admin

```bash
docker compose exec web python manage.py createsuperuser
```

Then sign in at `http://localhost:8001/admin/`.

### Exercise it

- In the browser at http://localhost:8001: sign up (enter a home area to exercise live
  geocoding), post a solid, open the feed, then from a second account place a bid; as the asker,
  choose it. Watch the **🔔 notifications** badge update, open the Messages thread, and try the
  moderation tools at `/admin/`.
- Email flows: on **Account & security**, add an email (your password is asked for), then copy the
  confirmation link from `docker compose logs web` and open it. Sign out, use **Forgot your
  password or username?** on the sign-in page, and follow the reset link from the log the same way.
- Watch the scheduler fire the periodic jobs: `docker compose logs -f scheduler`
  (supercronic runs `expire_solids` every 15 min, `sweep_sessions` hourly).

### Prove the key behaviors

```bash
# Redis down degrades to a cache miss, not a 500:
docker compose stop redis          # then use place-search in the UI — still works
docker compose start redis

# The boot gate refuses a broken geocoder config:
#   set LOCATIONIQ_API_KEY= (empty) and GEOCODER_ALLOW_STUB=0 in .env, then:
docker compose up web              # web migrates, then Exits (1) with a clear CommandError

# Run the test suite inside the container:
docker compose exec web python manage.py test
```

### Share it at a public URL (Cloudflare Quick Tunnel)

```bash
docker compose -f docker-compose.yml -f docker-compose.tunnel.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.tunnel.yml logs tunnel | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
```

`docker-compose.tunnel.yml` adds a `tunnel` service (cloudflared) that publishes `web` at a random
`https://<words>.trycloudflare.com` URL: no Cloudflare account or domain needed, and the URL lasts
only while the tunnel runs (a restart gives a new one). It also tells Django it's behind a TLS proxy
and sends Secure cookies. `.env` must allow the host: `.trycloudflare.com` in
`DJANGO_ALLOWED_HOSTS` and `https://*.trycloudflare.com` in `DJANGO_CSRF_TRUSTED_ORIGINS`.
Anyone with the URL can reach the app, including `/admin/`, so use a strong superuser password.
Quick Tunnels are meant for quick demos; the real deployment is on Render (see Production below).

### Tear down

```bash
docker compose down                # stop; keeps the pgdata volume (data persists)
docker compose down -v             # also wipe the database volume for a clean slate
```

### Notes

- **Geocoding is required to boot.** Signup home addresses and any non-remote solid depend on it,
  so `web` runs `manage.py check_geocoder` at startup and **refuses to boot if it can't make a live
  geocoder call** (it tries a few times, seconds apart — a negligible slice of the daily budget).
  Set a real `LOCATIONIQ_API_KEY` in `.env`. To run the limited recorded stub instead (demo only —
  resolves ~8 NY-area fixtures), set `GEOCODER_ALLOW_STUB=1`.
- **Scaling:** raise gunicorn `-w`/add `web` replicas freely — the Redis cache is already shared,
  and sessions live in Postgres.
- **Secrets:** `.env` is git-ignored; never commit it. For a hardened production deploy, use
  Docker/Compose **secrets** or your orchestrator's secret store instead of a plaintext file, and
  serve behind a TLS-terminating proxy with `DJANGO_SECURE_COOKIES=1` and `DJANGO_BEHIND_TLS_PROXY=1`.
- **Host DB access** (optional): add `ports: ["5433:5432"]` to the `db` service, then
  `psql -h localhost -p 5433 -U solid`.

## Production (Render)

Production runs on Render, gated by Cloudflare Access at `https://wesolid.co`. The whole setup is
declared in `render.yaml`; see `design/deployment.md` for the step-by-step procedure.

Email goes out through Postmark (`POSTMARK_SERVER_TOKEN`, set by hand on `solid-web`), and mail to
`hello@wesolid.co` is forwarded by Cloudflare Email Routing. The DNS records and checks are in
`design/deployment.md` → Email; the feature itself is described in `design/email.md`.

## Out of scope (this cut)

nginx/TLS termination in the Compose stack (in production, Cloudflare and Render terminate TLS),
CI image publishing, and a dev-mode compose override — local development uses the `server/` venv +
`runserver` directly.

## Local development (without Docker)

The `server/` directory has its own venv and a separate `server/.env` (with
`POSTGRES_HOST=127.0.0.1`). See `CLAUDE.md` for the dev-box specifics (test DB setup, etc.).
