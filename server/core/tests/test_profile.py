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

    def _post(self, **overrides):
        # A valid Midtown East pick (neighborhood → public "Manhattan"), overridable.
        data = {
            "name": "Uma User",
            "home_lat": "40.7598219",
            "home_lon": "-73.9724708",
            "home_granularity": "neighborhood",
            "home_place_name": "Midtown East",
            "home_label": "Manhattan",
            "linkedin_url": "",
        }
        data.update(overrides)
        return self.client.post(reverse("edit_profile"), data)

    def test_valid_pick_sets_point_and_derived_fields(self):
        self._post(linkedin_url="https://linkedin.com/in/uma")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.home_point)
        self.assertAlmostEqual(self.user.home_point.y, 40.7598219, places=4)  # lat
        self.assertAlmostEqual(self.user.home_point.x, -73.9724708, places=4)  # lon
        self.assertEqual(self.user.home_place_name, "Midtown East")
        self.assertEqual(self.user.home_granularity, "neighborhood")
        self.assertEqual(self.user.home_label, "Manhattan")  # public coarse
        self.assertEqual(self.user.linkedin_url, "https://linkedin.com/in/uma")

    def test_profile_shows_only_public_coarse_label(self):
        self._post()
        prof = self.client.get(reverse("profile", args=[self.user.id]))
        self.assertContains(prof, "Manhattan")
        self.assertNotContains(prof, "Midtown East")  # precise place stays private

    def test_clearing_home_nulls_all_fields(self):
        self._post()
        self._post(home_lat="", home_lon="", home_granularity="", home_place_name="", home_label="")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.home_point)
        self.assertIsNone(self.user.home_label)
        self.assertIsNone(self.user.home_granularity)
        self.assertIsNone(self.user.home_place_name)

    def test_partial_pick_is_rejected(self):
        resp = self._post(home_lon="")  # lat without lon
        self.assertEqual(resp.status_code, 200)  # re-render, not redirect
        self.user.refresh_from_db()
        self.assertIsNone(self.user.home_point)

    def test_region_granularity_is_rejected(self):
        resp = self._post(home_granularity="region")
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.home_point)
