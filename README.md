# Solid

A web app for asking friends and strangers for a **solid** — a small, non-professional favor.
Django + GeoDjango, PostgreSQL + PostGIS, server-rendered.

See `high_level_spec.txt` for the product spec and `design/` for the data model and API surface.

## Run it with Docker (portable)

```bash
cp .env.example .env      # then edit .env — set DJANGO_SECRET_KEY and POSTGRES_PASSWORD
docker compose up --build
```

The app comes up at **http://localhost:8001** (port kept clear of the dev server's 8000).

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

## Out of scope (this cut)

nginx/TLS termination (assume a proxy in front for real prod), CI image publishing, and a
dev-mode compose override — local development uses the `server/` venv + `runserver` directly.

## Local development (without Docker)

The `server/` directory has its own venv and a separate `server/.env` (with
`POSTGRES_HOST=127.0.0.1`). See `CLAUDE.md` for the dev-box specifics (test DB setup, etc.).
