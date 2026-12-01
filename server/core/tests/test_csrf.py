from django.test import Client, TestCase
from django.urls import reverse

from core.models import Session
from .factories import make_user


class StaleTokenTests(TestCase):
    """Login rotates the CSRF token, so a page loaded before the latest sign-in posts a stale one."""

    def setUp(self):
        self.user = make_user("myself", "Mel Member")
        self.client = Client(enforce_csrf_checks=True)
        self.client.login(username="myself", password="pw-myself")

    def test_logout_works_with_a_stale_token(self):
        resp = self.client.post(reverse("logout"), {"csrfmiddlewaretoken": "stale" * 8})
        self.assertRedirects(resp, reverse("landing"))
        self.assertFalse(Session.objects.filter(user=self.user).exists())

    def test_logout_still_requires_post(self):
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertTrue(Session.objects.filter(user=self.user).exists())

    def test_other_forms_show_a_readable_page(self):
        resp = self.client.post(
            reverse("add_email"),
            {"csrfmiddlewaretoken": "stale" * 8, "email": "m@example.com", "password": "pw-myself"},
            HTTP_REFERER="http://testserver/me/account/",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "This page was out of date", status_code=403)
        self.assertContains(resp, 'href="http://testserver/me/account/"', status_code=403)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.pending_email)

    def test_back_link_ignores_an_offsite_referer(self):
        resp = self.client.post(reverse("add_email"), HTTP_REFERER="https://evil.example/x")
        self.assertNotContains(resp, "evil.example", status_code=403)
        self.assertContains(resp, f'href="{reverse("feed")}"', status_code=403)
