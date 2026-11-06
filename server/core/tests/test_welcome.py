from django.test import TestCase
from django.urls import reverse

from .factories import make_user


class WelcomeTests(TestCase):
    """The post-signup "tetrahedron moment" (design/platonic-solids.md, surfacing #2)."""

    def setUp(self):
        self.user = make_user("jordan", "Jordan Rivera")
        self.client.login(username="jordan", password="pw-jordan")

    def test_names_the_tetrahedron_and_greets_by_first_name(self):
        resp = self.client.get(reverse("welcome"))
        self.assertContains(resp, "Welcome, Jordan.")
        self.assertContains(resp, "solids/tetrahedron.svg")
        self.assertContains(resp, "tetrahedron</b>, for joining")
        # Joining is already earned, so the remaining four firsts are "four more" (not "five").
        self.assertContains(resp, "There are four more to collect")
        self.assertNotContains(resp, "five to collect")

    def test_leads_with_asking_then_feed_and_collection(self):
        body = self.client.get(reverse("welcome")).content.decode()
        ask = body.index(reverse("new_solid"))
        self.assertLess(ask, body.index('href="' + reverse("feed") + '"', ask))  # ask comes first
        self.assertIn(reverse("profile", args=[self.user.id]), body)
        self.assertIn(f'see them on your <a href="{reverse("profile", args=[self.user.id])}">profile page</a>', body)

    def test_no_scoreboard(self):
        # Guardrail: non-competitive, so no "1/5"-style counter or progress framing.
        resp = self.client.get(reverse("welcome"))
        self.assertNotContains(resp, "1/5")
        self.assertNotContains(resp, "1 of 5")

    def test_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("welcome"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp.url)
