"""Django settings for the Solid app (walking skeleton)."""
from pathlib import Path
import os
import sys

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
# Required by Django for unsafe requests when served behind a proxy/host in production.
CSRF_TRUSTED_ORIGINS = [
    o for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.gis",
    "django.contrib.postgres",  # GinIndex/GistIndex support
    "anymail",  # transactional email via Postmark (see the Email section below)
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Origin-side Cloudflare Access check (no-op unless CF_ACCESS_* are set); early, so
    # nothing else (static files included) is served to a request that skipped Cloudflare.
    "core.cloudflare_access.CloudflareAccessMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serve static files in-process (prod)
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.SessionActivityMiddleware",  # throttled sliding renewal + audit
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.notifications",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# GeoDjango + PostGIS
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.environ.get("POSTGRES_DB", "solid"),
        "USER": os.environ.get("POSTGRES_USER", "solid"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "solid"),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}

AUTH_USER_MODEL = "core.User"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        # Our User has `name` (not Django's first_name/last_name), so list its fields explicitly.
        "OPTIONS": {"user_attributes": ("username", "name", "email")},
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Under `manage.py test`, swap the deliberately-slow PBKDF2 hasher (the whole point of
# which is to be expensive) for a fast one. The suite creates and logs in many users; real
# hashing dominates runtime (~60x slower) and buys nothing in tests. Production is untouched.
if len(sys.argv) > 1 and sys.argv[1] == "test":
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# WhiteNoise serves static files in-process. Compressed + hashed (manifest) storage is used
# only in production — the manifest is produced by `collectstatic`, which dev doesn't run, so
# DEBUG keeps the plain storage (no manifest lookup, host dev + tests unaffected).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

# Shared cache (geocode-result dedup) when REDIS_URL is set — i.e. the container stack. The
# ResilientRedisCache degrades to a miss on a Redis outage (never a 500). Without REDIS_URL
# (host dev, tests) Django's default per-process LocMemCache is used — no Redis/redis-py needed.
REDIS_URL = os.environ.get("REDIS_URL", "")
if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "core.cache.ResilientRedisCache",
            "LOCATION": REDIS_URL,
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Auth flow
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "feed"

# --- Email (design/email.md) ---
# Postmark via django-anymail when POSTMARK_SERVER_TOKEN is set (production); otherwise the
# console backend prints messages to the server log (dev). Tests always use Django's locmem.
POSTMARK_SERVER_TOKEN = os.environ.get("POSTMARK_SERVER_TOKEN", "")
if POSTMARK_SERVER_TOKEN:
    EMAIL_BACKEND = "anymail.backends.postmark.EmailBackend"
    ANYMAIL = {"POSTMARK_SERVER_TOKEN": POSTMARK_SERVER_TOKEN}
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Solid <hello@wesolid.co>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Links in emails are built from this fixed origin, never from the request's Host header, so a
# forged Host can't poison a reset link. No trailing slash.
SITE_ORIGIN = os.environ.get("SITE_ORIGIN", "http://localhost:8000").rstrip("/")
# How long a password-reset link stays valid (seconds; Django's setting).
PASSWORD_RESET_TIMEOUT = 60 * 60
LOGOUT_REDIRECT_URL = "landing"
# A readable page instead of Django's bare 403 when a form's CSRF token is stale or missing.
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

# Geocoding (see core/geocoding.py). With a key, the LocationIQ provider is used;
# without one, a stub of recorded responses backs keyless dev + the test suite.
LOCATIONIQ_API_KEY = os.environ.get("LOCATIONIQ_API_KEY", "")
# The boot gate (manage.py check_geocoder, run from the container entrypoint) refuses to
# start without a *working* geocoder. Dev (DEBUG) tolerates the keyless stub; in production
# set GEOCODER_ALLOW_STUB=1 to deliberately run on the stub instead of a real key.
GEOCODER_ALLOW_STUB = os.environ.get("GEOCODER_ALLOW_STUB", "0") == "1"

# Session policy (see core/sessions.py + core/session_policy.py + core/middleware.py).
# Custom engine: key stored hashed, per-user revoke, absolute cap, remember-me.
from core.session_policy import SESSION_IDLE_DEFAULT  # noqa: E402

SESSION_ENGINE = "core.sessions"
# Default (non-remember) login: a browser-session cookie with the short idle window;
# "remember me" overrides both via set_expiry at login (see the login view).
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = int(SESSION_IDLE_DEFAULT.total_seconds())

# Cookie hardening. `Secure` is driven by an explicit env flag (not tied to DEBUG): a
# containerized run over plain-http localhost keeps DEBUG off yet still needs the cookies to
# send, so secure cookies stay opt-in. Default on outside DEBUG; behind a real TLS proxy set
# DJANGO_SECURE_COOKIES=1. See SECURE_PROXY_SSL_HEADER below.
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
_secure_cookies = os.environ.get("DJANGO_SECURE_COOKIES", "0" if DEBUG else "1") == "1"
SESSION_COOKIE_SECURE = _secure_cookies
CSRF_COOKIE_SECURE = _secure_cookies
# Behind a TLS-terminating reverse proxy: trust its X-Forwarded-Proto so Django knows the
# original request was HTTPS, and the last X-Forwarded-For hop (the one it appends) as the
# client IP (see core.views._client_ip). Without a proxy, both headers are client-controlled
# and ignored.
BEHIND_TLS_PROXY = os.environ.get("DJANGO_BEHIND_TLS_PROXY") == "1"

# Cloudflare Access (see core/cloudflare_access.py). Set both to require a valid Access token
# on every request except the health check: the team name (or <team>.cloudflareaccess.com)
# and the Access application's AUD tag. Unset = disabled (local dev, tests, Docker stack).
CF_ACCESS_TEAM_DOMAIN = os.environ.get("CF_ACCESS_TEAM_DOMAIN", "")
CF_ACCESS_AUD = os.environ.get("CF_ACCESS_AUD", "")
if BEHIND_TLS_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
