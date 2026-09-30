from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Session
from core.session_policy import (
    SESSION_IDLE_DEFAULT,
    SESSION_IDLE_REMEMBER,
    SESSION_RENEW_THROTTLE,
)
from core.sessions import SessionStore, hash_key
from .factories import make_user


def _pw(user):
    return "pw-" + user.email


def _login(client, user, remember=False):
    data = {"username": user.email, "password": _pw(user)}
    if remember:
        data["remember_me"] = "on"
    return client.post(reverse("login"), data)


class SessionEngineTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")

    def _row(self, client):
        raw = client.cookies["sessionid"].value
        return raw, Session.objects.get(session_key=hash_key(raw))

    def test_db_stores_only_the_hashed_key(self):
        _login(self.client, self.user)
        raw, row = self._row(self.client)
        self.assertEqual(row.session_key, hash_key(raw))
        self.assertNotEqual(row.session_key, raw)
        self.assertFalse(Session.objects.filter(session_key=raw).exists())
        self.assertEqual(row.user_id, self.user.id)

    def test_anonymous_session_has_no_user(self):
        store = SessionStore()
        store["seen"] = True
        store.save()
        row = Session.objects.get(session_key=hash_key(store.session_key))
        self.assertIsNone(row.user_id)
        self.assertIsNotNone(row.absolute_expires_at)  # cap set even for anon

    def test_remember_me_uses_persistent_window(self):
        _login(self.client, self.user, remember=True)
        _, row = self._row(self.client)
        self.assertTrue(row.persistent)
        drift = (row.expire_date - timezone.now()) - SESSION_IDLE_REMEMBER
        self.assertLess(abs(drift), timedelta(minutes=5))
        self.assertTrue(self.client.cookies["sessionid"]["max-age"])  # persistent cookie

    def test_default_login_uses_browser_session_window(self):
        _login(self.client, self.user)
        _, row = self._row(self.client)
        self.assertFalse(row.persistent)
        drift = (row.expire_date - timezone.now()) - SESSION_IDLE_DEFAULT
        self.assertLess(abs(drift), timedelta(minutes=5))
        self.assertFalse(self.client.cookies["sessionid"]["max-age"])  # browser-session cookie


class AbsoluteCapTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")

    def test_session_past_absolute_cap_is_rejected(self):
        _login(self.client, self.user)
        raw = self.client.cookies["sessionid"].value
        row = Session.objects.get(session_key=hash_key(raw))
        # Fresh idle window, but the hard cap has passed.
        row.expire_date = timezone.now() + SESSION_IDLE_DEFAULT
        row.absolute_expires_at = timezone.now() - timedelta(minutes=1)
        row.save()
        resp = self.client.get(reverse("feed"))
        self.assertIn(reverse("login"), resp.url)  # bounced → anonymous


class SlidingRenewalTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")
        _login(self.client, self.user)
        self.raw = self.client.cookies["sessionid"].value

    def _row(self):
        return Session.objects.get(session_key=hash_key(self.raw))

    def test_slides_after_throttle_window(self):
        row = self._row()
        stale = timezone.now() - SESSION_RENEW_THROTTLE - timedelta(minutes=1)
        Session.objects.filter(pk=row.pk).update(
            last_seen_at=stale, expire_date=timezone.now() + timedelta(minutes=1)
        )
        self.client.get(reverse("feed"))
        row = self._row()
        self.assertGreater(row.last_seen_at, stale)  # bumped
        drift = (row.expire_date - timezone.now()) - SESSION_IDLE_DEFAULT
        self.assertLess(abs(drift), timedelta(minutes=5))  # slid forward

    def test_within_throttle_no_write(self):
        recent = timezone.now()
        Session.objects.filter(pk=self._row().pk).update(last_seen_at=recent)
        before = self._row().last_seen_at
        self.client.get(reverse("feed"))  # read-only request, within throttle
        self.assertEqual(self._row().last_seen_at, before)  # not rewritten


class RevocationTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")
        self.a = Client()
        self.b = Client()
        _login(self.a, self.user)
        _login(self.b, self.user)

    def test_logout_everywhere_kills_all_sessions(self):
        self.assertEqual(Session.objects.filter(user=self.user).count(), 2)
        self.a.post(reverse("logout_everywhere"))
        self.assertEqual(Session.objects.filter(user=self.user).count(), 0)
        self.assertIn(reverse("login"), self.b.get(reverse("feed")).url)  # B signed out

    def test_password_change_deletes_other_sessions(self):
        resp = self.a.post(
            reverse("change_password"),
            {
                "old_password": _pw(self.user),
                "new_password1": "fresh-Passw0rd!",
                "new_password2": "fresh-Passw0rd!",
            },
        )
        self.assertRedirects(resp, reverse("account"))
        # A stays in (its key was rotated + re-primed); B is gone.
        self.assertEqual(Session.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.a.get(reverse("feed")).status_code, 200)
        self.assertIn(reverse("login"), self.b.get(reverse("feed")).url)


class ClientIpAuditTests(TestCase):
    """The session's audit ip must not be spoofable via X-Forwarded-For, and a malformed
    header must never break login (the column is inet)."""

    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")

    def _login_with(self, **headers):
        client = Client(**headers)
        resp = _login(client, self.user)
        raw = client.cookies["sessionid"].value
        return resp, Session.objects.get(session_key=hash_key(raw))

    @override_settings(BEHIND_TLS_PROXY=False)
    def test_forwarded_for_ignored_without_a_proxy(self):
        _, row = self._login_with(HTTP_X_FORWARDED_FOR="6.6.6.6", REMOTE_ADDR="10.0.0.5")
        self.assertEqual(row.ip, "10.0.0.5")

    @override_settings(BEHIND_TLS_PROXY=True)
    def test_behind_proxy_uses_last_hop_not_client_supplied_first(self):
        # The client forged "6.6.6.6"; our proxy appended the real peer address last.
        _, row = self._login_with(
            HTTP_X_FORWARDED_FOR="6.6.6.6, 203.0.113.7", REMOTE_ADDR="10.0.0.2"
        )
        self.assertEqual(row.ip, "203.0.113.7")

    @override_settings(BEHIND_TLS_PROXY=True)
    def test_malformed_forwarded_for_does_not_break_login(self):
        resp, row = self._login_with(HTTP_X_FORWARDED_FOR="not-an-ip", REMOTE_ADDR="10.0.0.2")
        self.assertEqual(resp.status_code, 302)  # logged in, no 500
        self.assertIsNone(row.ip)
