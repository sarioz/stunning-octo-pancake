#!/usr/bin/env bash
# Container entrypoint. Waits for Postgres, migrates once (web role only), then execs the
# service command (gunicorn or supercronic). ROLE is set per-service in docker-compose.yml.
set -euo pipefail

echo "Waiting for Postgres at ${POSTGRES_HOST:-db}:${POSTGRES_PORT:-5432}..."
until python -c "
import os, psycopg2
psycopg2.connect(
    dbname=os.environ['POSTGRES_DB'], user=os.environ['POSTGRES_USER'],
    password=os.environ['POSTGRES_PASSWORD'],
    host=os.environ.get('POSTGRES_HOST', 'db'), port=os.environ.get('POSTGRES_PORT', '5432'),
).close()
" 2>/dev/null; do
    sleep 1
done
echo "Postgres is up."

# Only the web service migrates, so the scheduler doesn't race it on startup.
if [ "${ROLE:-web}" = "web" ]; then
    echo "Applying migrations..."
    python manage.py migrate --noinput
    # Refuse to boot if the geocoder can't actually be reached — geocoding is required for
    # signup home addresses and non-remote solids. Exits non-zero here (set -e) on failure.
    echo "Verifying geocoder reachability..."
    python manage.py check_geocoder
fi

exec "$@"
