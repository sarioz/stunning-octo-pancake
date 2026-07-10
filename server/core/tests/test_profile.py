from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Solid, SolidStatus
from .factories import make_user


class ProfileTests(TestCase):
    """Public profile: derived history stats, visible to signed-in members, no private data."""

    def setUp(self):
        self.viewer = make_user("viewer@example.com", "Val Viewer")
        self.subject = make_user("subject@example.com", "Sue Subject")
        self.host = make_user("host@example.com", "Hank Host")
        # Subject completed two solids for others (fulfilled bids on resolved solids).
        for hrs in (2, 3):
            s = Solid.objects.create(
                asker=self.host, description="a task", location_mode="remote",
                status=SolidStatus.RESOLVED, actual_hours=hrs,
            )
            Bid.objects.create(solid=s, bidder=self.subject, status=BidStatus.FULFILLED)
        # Subject asked one resolved solid.
        Solid.objects.create(
            asker=self.subject, description="my resolved ask", location_mode="remote",
            status=SolidStatus.RESOLVED, actual_hours=3,
        )

    def get_profile(self):
        self.client.login(email="viewer@example.com", password="pw-viewer@example.com")
        return self.client.get(reverse("profile", args=[self.subject.id]))

    def test_history_stats(self):
        resp = self.get_profile()
        self.assertContains(resp, "Sue Subject")
        self.assertEqual(resp.context["completed_count"], 2)
        self.assertEqual(resp.context["completed_hours"], 5)
        self.assertEqual(resp.context["resolved_count"], 1)
        self.assertEqual(resp.context["resolved_hours"], 3)

    def test_profile_hides_email(self):
        resp = self.get_profile()
        self.assertNotContains(resp, "subject@example.com")

    def test_profile_requires_login(self):
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertEqual(resp.status_code, 302)

    def test_self_flag(self):
        self.client.login(email="subject@example.com", password="pw-subject@example.com")
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertTrue(resp.context["is_self"])


class ProfileEditTests(TestCase):
    def setUp(self):
        self.user = make_user("uma@example.com", "Uma User")
        self.assertTrue(self.client.login(email="uma@example.com", password="pw-uma@example.com"))

    def test_edit_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("edit_profile"))
        self.assertEqual(resp.status_code, 302)

    def test_update_home_and_linkedin(self):
        self.client.post(
            reverse("edit_profile"),
            {
                "name": "Uma User",
                "home_label": "The Greater Boston Area",
                "linkedin_url": "https://linkedin.com/in/uma",
            },
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.home_label, "The Greater Boston Area")
        self.assertEqual(self.user.linkedin_url, "https://linkedin.com/in/uma")
        prof = self.client.get(reverse("profile", args=[self.user.id]))
        self.assertContains(prof, "The Greater Boston Area")

    def test_blank_optional_fields_store_null(self):
        self.user.home_label = "somewhere"
        self.user.linkedin_url = "https://example.com/x"
        self.user.save()
        self.client.post(
            reverse("edit_profile"),
            {"name": "Uma User", "home_label": "", "linkedin_url": ""},
        )
        self.user.refresh_from_db()
        self.assertIsNone(self.user.home_label)
        self.assertIsNone(self.user.linkedin_url)
