import json
import time
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core import cloudflare_access
from core.models import Session
from core.sessions import hash_key
from core.views import HEALTHZ_OK_BODY
from .factories import make_user

TEAM = "wesolid"
ISSUER = "https://wesolid.cloudflareaccess.com"
AUD = "test-aud-tag"


def _keypair(kid):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid=kid, alg="RS256", use="sig")
    return key, jwk


GOOD_KEY, GOOD_JWK = _keypair("good")
ROGUE_KEY, _ = _keypair("good")  # same kid, different key: a forged token


def _token(key=GOOD_KEY, kid="good", **overrides):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": [AUD], "iat": now, "exp": now + 600, "email": "t@example.com"}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


@override_settings(CF_ACCESS_TEAM_DOMAIN=TEAM, CF_ACCESS_AUD=AUD)
class AccessEnforcedTests(TestCase):
    def setUp(self):
        cloudflare_access._jwks_clients.clear()  # don't reuse a client across tests
        patcher = patch.object(jwt.PyJWKClient, "fetch_data", return_value={"keys": [GOOD_JWK]})
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def _get(self, path, token=None, **headers):
        if token is not None:
            headers["HTTP_CF_ACCESS_JWT_ASSERTION"] = token
        return self.client.get(path, **headers)

    def test_no_token_is_forbidden(self):
        self.assertEqual(self._get("/login/").status_code, 403)

    def test_static_and_admin_are_gated_too(self):
        self.assertEqual(self._get("/admin/login/").status_code, 403)
        self.assertEqual(self._get("/static/favicon.svg").status_code, 403)

    def test_valid_token_is_let_through(self):
        resp = self._get("/login/", token=_token())
        self.assertEqual(resp.status_code, 200)

    def test_keys_are_fetched_from_the_team_certs_url(self):
        self._get("/login/", token=_token())
        client = cloudflare_access._jwks_clients[ISSUER]
        self.assertEqual(client.uri, f"{ISSUER}/cdn-cgi/access/certs")

    def test_forged_signature_is_forbidden(self):
        self.assertEqual(self._get("/login/", token=_token(key=ROGUE_KEY)).status_code, 403)

    def test_wrong_audience_is_forbidden(self):
        self.assertEqual(self._get("/login/", token=_token(aud=["another-app"])).status_code, 403)

    def test_wrong_issuer_is_forbidden(self):
        bad = _token(iss="https://evil.cloudflareaccess.com")
        self.assertEqual(self._get("/login/", token=bad).status_code, 403)

    def test_expired_token_is_forbidden(self):
        old = int(time.time()) - 3600
        self.assertEqual(self._get("/login/", token=_token(iat=old, exp=old + 60)).status_code, 403)

    def test_unknown_key_id_is_forbidden(self):
        self.assertEqual(self._get("/login/", token=_token(kid="unknown")).status_code, 403)

    def test_garbage_token_is_forbidden(self):
        self.assertEqual(self._get("/login/", token="not-a-jwt").status_code, 403)

    def test_healthz_is_exempt(self):
        resp = self._get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content.decode(), HEALTHZ_OK_BODY)

    def test_team_domain_accepts_full_hostname(self):
        with override_settings(CF_ACCESS_TEAM_DOMAIN="wesolid.cloudflareaccess.com"):
            self.assertEqual(self._get("/login/", token=_token()).status_code, 200)

    def test_client_ip_comes_from_cf_connecting_ip(self):
        user = make_user("jordan", "Jordan Rivera")
        client = Client(
            HTTP_CF_ACCESS_JWT_ASSERTION=_token(),
            HTTP_CF_CONNECTING_IP="203.0.113.9",
            HTTP_X_FORWARDED_FOR="6.6.6.6, 172.64.0.1",  # a spoof + Cloudflare's edge
            REMOTE_ADDR="10.0.0.2",
        )
        client.post(reverse("login"), {"username": user.username, "password": "pw-jordan"})
        row = Session.objects.get(session_key=hash_key(client.cookies["sessionid"].value))
        self.assertEqual(row.ip, "203.0.113.9")


class AccessDisabledTests(TestCase):
    def test_disabled_without_settings(self):
        # Local dev / tests / Docker: no CF_ACCESS_* -> no token needed.
        self.assertEqual(self.client.get("/login/").status_code, 200)

    @override_settings(CF_ACCESS_TEAM_DOMAIN=TEAM, CF_ACCESS_AUD="")
    def test_disabled_unless_both_settings_present(self):
        self.assertEqual(self.client.get("/login/").status_code, 200)


class HealthzTests(TestCase):
    def test_ok_when_database_answers(self):
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content.decode(), HEALTHZ_OK_BODY)

    def test_503_when_database_unreachable(self):
        with patch("core.views.connection.cursor", side_effect=DatabaseError("down")):
            resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 503)
