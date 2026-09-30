from django.test import TestCase
from django.urls import reverse

from core.models import Solid, SolidStatus
from .factories import make_user


class NewSolidLocationTests(TestCase):
    """Posting a solid: remote takes no location; in-person requires a valid pick."""

    def setUp(self):
        self.user = make_user("asker@example.com", "Ada Asker")
        self.assertTrue(self.client.login(email=self.user.email, password="pw-" + self.user.email))

    def _post(self, **overrides):
        data = {
            "description": "Help me move a couch",
            "size_hours": "",
            "location_mode": "remote",
            "expires_in_days": "30",
            # picker hidden fields (empty by default)
            "location_lat": "",
            "location_lon": "",
            "location_granularity": "",
            "location_place_name": "",
            "location_label": "",
        }
        data.update(overrides)
        return self.client.post(reverse("new_solid"), data)

    def _midtown(self, **overrides):
        pick = {
            "location_mode": "required",
            "location_lat": "40.7598219",
            "location_lon": "-73.9724708",
            "location_granularity": "neighborhood",
            "location_place_name": "Midtown East",
            "location_label": "Midtown East, Manhattan",
        }
        pick.update(overrides)
        return self._post(**pick)

    def test_form_defaults_to_in_person(self):
        # Required-by-default: a mis-set remote favor is silent; in-person self-corrects.
        resp = self.client.get(reverse("new_solid"))
        self.assertEqual(resp.context["form"]["location_mode"].value(), "required")

    def test_remote_solid_stores_no_location(self):
        resp = self._post()
        self.assertRedirects(resp, reverse("feed"))
        solid = Solid.objects.get(asker=self.user)
        self.assertEqual(solid.location_mode, "remote")
        self.assertIsNone(solid.location_point)
        self.assertIsNone(solid.location_label)
        self.assertIsNone(solid.location_granularity)

    def test_in_person_solid_stores_point_and_public_label(self):
        resp = self._midtown()
        self.assertRedirects(resp, reverse("feed"))
        solid = Solid.objects.get(asker=self.user)
        self.assertIsNotNone(solid.location_point)
        self.assertAlmostEqual(solid.location_point.y, 40.7598219, places=4)  # lat
        self.assertAlmostEqual(solid.location_point.x, -73.9724708, places=4)  # lon
        self.assertEqual(solid.location_label, "Midtown East, Manhattan")  # public coarse
        self.assertEqual(solid.location_granularity, "neighborhood")

    def test_address_pick_stores_precise_note_privately(self):
        precise = "365, 5th Avenue, Midtown South, Manhattan, New York, New York, 10016, USA"
        resp = self._post(
            location_mode="required",
            location_lat="40.74851885",
            location_lon="-73.98363927",
            location_granularity="neighborhood",
            location_place_name="CUNY Graduate School and University Center",
            location_display_name=precise,
            location_label="Midtown South, Manhattan",
        )
        self.assertRedirects(resp, reverse("feed"))
        solid = Solid.objects.get(asker=self.user)
        self.assertEqual(solid.location_label, "Midtown South, Manhattan")  # public coarse
        self.assertEqual(solid.location_precise_note, precise)  # private, asker-only until shared
        self.assertIsNotNone(solid.location_point)

    def test_in_person_without_location_is_rejected(self):
        resp = self._post(location_mode="required")  # no pick
        self.assertEqual(resp.status_code, 200)  # re-render, not redirect
        self.assertFalse(Solid.objects.filter(asker=self.user).exists())

    def test_too_broad_pick_is_rejected(self):
        resp = self._midtown(location_granularity="region")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Solid.objects.filter(asker=self.user).exists())

    def test_partial_pick_is_rejected(self):
        resp = self._midtown(location_lon="")  # lat without lon
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Solid.objects.filter(asker=self.user).exists())

    def test_remote_ignores_a_stray_pick(self):
        # Mode remote but hidden fields populated (e.g., user switched back to remote).
        resp = self._midtown(location_mode="remote")
        self.assertRedirects(resp, reverse("feed"))
        solid = Solid.objects.get(asker=self.user)
        self.assertIsNone(solid.location_point)
        self.assertEqual(solid.status, SolidStatus.OPEN)
