from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Solid, SolidStatus, User
from .factories import make_user


class ProfileTests(TestCase):
    """Public profile: derived history stats, visible to signed-in members, no private data."""

    def setUp(self):
        self.viewer = make_user("viewer", "Val Viewer")
        self.subject = make_user("subject", "Sue Subject")
        self.host = make_user("host", "Hank Host")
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
        self.client.login(username="viewer", password="pw-viewer")
        return self.client.get(reverse("profile", args=[self.subject.id]))

    def test_history_stats(self):
        resp = self.get_profile()
        self.assertContains(resp, "Sue Subject")
        self.assertEqual(resp.context["completed_count"], 2)
        self.assertEqual(resp.context["completed_hours"], 5)
        self.assertEqual(resp.context["resolved_count"], 1)
        self.assertEqual(resp.context["resolved_hours"], 3)

    def test_profile_hides_username_and_email(self):
        # The username is a private sign-in handle; neither it nor an email is public.
        User.objects.filter(pk=self.subject.pk).update(
            username="zqxhandle", email="zqx@example.com"
        )
        resp = self.get_profile()
        self.assertNotContains(resp, "zqxhandle")
        self.assertNotContains(resp, "zqx@example.com")

    def test_profile_requires_login(self):
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertEqual(resp.status_code, 302)

    def test_self_flag(self):
        self.client.login(username="subject", password="pw-subject")
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertTrue(resp.context["is_self"])


class ProfileEditTests(TestCase):
    def setUp(self):
        self.user = make_user("uma", "Uma User")
        self.assertTrue(self.client.login(username="uma", password="pw-uma"))

    def test_edit_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("edit_profile"))
        self.assertEqual(resp.status_code, 302)

    # An exact home address: precise + private; the public label is neighborhood-level.
    ADDRESS = "365, 5th Avenue, Midtown South, Manhattan, New York, USA"

    def _post(self, **overrides):
        data = {
            "name": "Uma User",
            "home_lat": "40.74851885",
            "home_lon": "-73.98363927",
            "home_granularity": "neighborhood",
            "home_display_name": self.ADDRESS,
            "home_label": "Midtown South, Manhattan",
            "linkedin_url": "",
        }
        data.update(overrides)
        return self.client.post(reverse("edit_profile"), data)

    def test_name_cannot_be_changed_from_edit_profile(self):
        # Name is signup-only; a smuggled "name" field is ignored, the rest still saves.
        self._post(name="Someone Else", linkedin_url="https://linkedin.com/in/uma")
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, "Uma User")
        self.assertEqual(self.user.linkedin_url, "https://linkedin.com/in/uma")

    def test_edit_page_shows_name_read_only(self):
        resp = self.client.get(reverse("edit_profile"))
        self.assertContains(resp, "Uma User")
        self.assertNotContains(resp, 'name="name"')  # no input for it
        self.assertContains(resp, "Your name can't be changed.")
        self.assertNotContains(resp, "contact an admin")  # don't invite admin requests

    def test_valid_pick_sets_point_and_derived_fields(self):
        self._post(linkedin_url="https://linkedin.com/in/uma")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.home_point)
        self.assertAlmostEqual(self.user.home_point.y, 40.74851885, places=4)  # lat
        self.assertAlmostEqual(self.user.home_point.x, -73.98363927, places=4)  # lon
        self.assertEqual(self.user.home_place_name, self.ADDRESS)  # private, full pick
        self.assertEqual(self.user.home_granularity, "neighborhood")
        self.assertEqual(self.user.home_label, "Midtown South, Manhattan")  # public coarse
        self.assertEqual(self.user.linkedin_url, "https://linkedin.com/in/uma")

    def test_profile_shows_public_label_not_exact_address(self):
        self._post()
        prof = self.client.get(reverse("profile", args=[self.user.id]))
        self.assertContains(prof, "Midtown South, Manhattan")  # public neighborhood label
        self.assertNotContains(prof, "365")  # exact street address stays private

    def test_edit_prefills_stored_home(self):
        self._post()
        resp = self.client.get(reverse("edit_profile"))
        self.assertContains(resp, self.ADDRESS)  # the exact pick, ready to edit
        self.assertContains(resp, 'value="Midtown South, Manhattan"')  # home_label hidden

    def test_typed_but_unpicked_home_is_rejected(self):
        self._post()  # start with a saved home
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.home_point)
        # Now type text but select nothing (empty hidden fields, non-empty box).
        resp = self._post(
            home_lat="", home_lon="", home_granularity="",
            home_display_name="", home_label="", home_query="365 Fifth Ave (unresolved)",
        )
        self.assertEqual(resp.status_code, 200)  # re-render with error, not redirect
        self.assertContains(resp, "Pick your home from the suggestions")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.home_point)  # existing home preserved, not nulled

    def test_clearing_home_nulls_all_fields(self):
        self._post()
        self._post(home_lat="", home_lon="", home_granularity="", home_display_name="", home_label="")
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
