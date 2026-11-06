# GeoDjango-capable image for the Solid app (build context = ./server).
FROM python:3.12-slim-bookworm

# GeoDjango needs GDAL/GEOS/PROJ shared libs at runtime; binutils helps ctypes locate them.
# curl is only needed to fetch supercronic (removed with the apt lists to keep the layer lean).
RUN apt-get update && apt-get install --no-install-recommends -y \
        binutils \
        gdal-bin \
        libgdal-dev \
        libgeos-dev \
        libproj-dev \
        curl \
    && rm -rf /var/lib/apt/lists/*

# supercronic: container-native cron for the scheduler service (same image, different command).
# Pin version + checksum together; bump both from the supercronic releases page.
ENV SUPERCRONIC_URL=https://github.com/aptible/supercronic/releases/download/v0.2.29/supercronic-linux-amd64 \
    SUPERCRONIC=supercronic-linux-amd64 \
    SUPERCRONIC_SHA1SUM=cd48d45c4b10f3f0bfdd3a57d054cd05ac96812b
RUN curl -fsSLO "$SUPERCRONIC_URL" \
    && echo "${SUPERCRONIC_SHA1SUM}  ${SUPERCRONIC}" | sha1sum -c - \
    && chmod +x "$SUPERCRONIC" \
    && mv "$SUPERCRONIC" "/usr/local/bin/${SUPERCRONIC}" \
    && ln -s "/usr/local/bin/${SUPERCRONIC}" /usr/local/bin/supercronic

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first for layer caching.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . /app
RUN chmod +x /app/docker-entrypoint.sh

# Build the compressed, hashed static manifest (WhiteNoise). Forced non-DEBUG so the manifest
# storage is used; collectstatic touches no DB/cache, so no services are needed at build time.
RUN DJANGO_DEBUG=0 python manage.py collectstatic --noinput

# Run as an unprivileged user.
RUN useradd --system --create-home appuser && chown -R appuser:appuser /app
USER appuser

ENTRYPOINT ["/app/docker-entrypoint.sh"]
# PORT / WEB_CONCURRENCY come from the platform when set (Render assigns PORT); the compose
# file passes its own explicit command, so this default only matters elsewhere.
CMD ["sh", "-c", "exec gunicorn config.wsgi -b 0.0.0.0:${PORT:-8000} -w ${WEB_CONCURRENCY:-3}"]
