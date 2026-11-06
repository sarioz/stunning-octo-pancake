"""Origin-side enforcement of Cloudflare Access.

Cloudflare Access gates the site at Cloudflare's edge, but a request could still reach the
origin directly (Render routes by Host header, so someone could skip Cloudflare). So the app
verifies the signed JWT Access attaches to every request it lets through, in the
`Cf-Access-Jwt-Assertion` header (the documented header; the cookie isn't guaranteed):

- signature: RS256, against the team's published signing keys (fetched and cached; Access
  rotates them periodically, so they're never hard-coded);
- issuer: `https://<team>.cloudflareaccess.com`;
- audience: the Access application's AUD tag.

Enabled only when both `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD` are set, so local dev,
tests and the Docker stack are unaffected. Only `CF_ACCESS_EXEMPT_PATHS` (the health check)
skip the check: Render's health checks hit the origin directly without a token, and the
uptime monitor reaches it through an Access "Bypass" policy for that one path.
"""

import logging

import jwt
from django.conf import settings
from django.http import HttpResponseForbidden

logger = logging.getLogger(__name__)

# Paths served without an Access token. Keep this to endpoints that reveal nothing.
CF_ACCESS_EXEMPT_PATHS = frozenset({"/healthz"})

# How long fetched signing keys are reused before re-fetching (seconds).
CF_ACCESS_JWKS_CACHE_SECONDS = 60 * 60

_jwks_clients = {}


def _team_origin(team_domain):
    """Normalize "wesolid" / "wesolid.cloudflareaccess.com" / "https://…" to the issuer URL."""
    host = team_domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    if "." not in host:
        host = f"{host}.cloudflareaccess.com"
    return f"https://{host}"


def _jwks_client(issuer):
    client = _jwks_clients.get(issuer)
    if client is None:
        client = jwt.PyJWKClient(
            f"{issuer}/cdn-cgi/access/certs",
            cache_keys=True,
            lifespan=CF_ACCESS_JWKS_CACHE_SECONDS,
        )
        _jwks_clients[issuer] = client
    return client


def access_enabled():
    return bool(
        getattr(settings, "CF_ACCESS_TEAM_DOMAIN", "") and getattr(settings, "CF_ACCESS_AUD", "")
    )


def verify_access_token(token):
    """Return the token's claims if it's a valid Access JWT for this app, else raise
    jwt.PyJWTError (any failure: bad signature, wrong issuer/audience, expired, unknown key)."""
    issuer = _team_origin(settings.CF_ACCESS_TEAM_DOMAIN)
    signing_key = _jwks_client(issuer).get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=settings.CF_ACCESS_AUD,
        issuer=issuer,
        options={"require": ["exp", "iat", "iss", "aud"]},
    )


class CloudflareAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if access_enabled() and request.path not in CF_ACCESS_EXEMPT_PATHS:
            token = request.headers.get("Cf-Access-Jwt-Assertion", "")
            if not token:
                return HttpResponseForbidden("Forbidden")
            try:
                request.cf_access_claims = verify_access_token(token)
            except jwt.PyJWTError as exc:
                logger.warning("Rejected request with invalid Cloudflare Access token: %s", exc)
                return HttpResponseForbidden("Forbidden")
        return self.get_response(request)
