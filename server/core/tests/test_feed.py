from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, LocationMode, Solid, SolidStatus
from .factories import make_user

# Home base near Times Square; near/far picked so radius=5 splits them.
HOME = Point(-73.985, 40.758, srid=4326)  # (lon, lat)
NEAR = Point(-73.980, 40.750, srid=4326)  # ~0.6 mi from HOME
FAR = Point(-73.985, 40.550, srid=4326)   # ~14 mi from HOME


class FeedProximityTests(TestCase):
    def setUp(self):
        self.viewer = make_user("viewer@example.com", "Val Viewer", home_point=HOME)
        self.poster = make_user("poster@example.com", "Pat Poster")

    def _solid(self, description, *, point=None, mode=None, hours=None):
        return Solid.objects.create(
            asker=self.poster,
            description=description,
            size_hours=hours,
            location_mode=mode or (LocationMode.REMOTE if point is None else LocationMode.REQUIRED),
            location_point=point,
            location_label="Somewhere" if point is not None else None,
            status=SolidStatus.OPEN,
        )

    def _get(self, **params):
        self.client.login(email="viewer@example.com", password="pw-viewer@example.com")
        return self.client.get(reverse("feed"), params)

    def test_in_person_within_radius_shown_with_distance(self):
        self._solid("Walk my dog nearby", point=NEAR)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertContains(resp, "Walk my dog nearby")
        self.assertContains(resp, "mi away")

    def test_in_person_beyond_radius_hidden(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Move a couch far away", point=FAR)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertContains(resp, "Walk my dog nearby")
        self.assertNotContains(resp, "Move a couch far away")

    def test_wider_radius_includes_far_solid(self):
        self._solid("Move a couch far away", point=FAR)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Move a couch far away")

    def test_remote_excluded_when_box_unticked(self):
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25")  # no remote param → unticked
        self.assertNotContains(resp, "Proofread my essay")

    def test_remote_shown_when_box_ticked(self):
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Proofread my essay")

    def test_no_in_person_shows_only_remote(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="none", remote="1")
        self.assertContains(resp, "Proofread my essay")
        self.assertNotContains(resp, "Walk my dog nearby")

    def test_neither_remote_nor_in_person_shows_nothing(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="none")  # both off
        self.assertNotContains(resp, "Walk my dog nearby")
        self.assertNotContains(resp, "Proofread my essay")

    def test_remote_sorts_before_in_person(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25", remote="1")
        body = resp.content.decode()
        self.assertLess(body.index("Proofread my essay"), body.index("Walk my dog nearby"))

    def test_max_hours_caps_size(self):
        self._solid("Quick two-hour help", point=NEAR, hours=2)
        self._solid("All-day ten-hour help", point=NEAR, hours=10)
        resp = self._get(filtered="1", radius="25", remote="1", max_hours="3")
        self.assertContains(resp, "Quick two-hour help")
        self.assertNotContains(resp, "All-day ten-hour help")

    def test_own_solids_excluded(self):
        # The viewer's own open ask should not appear in their feed.
        Solid.objects.create(
            asker=self.viewer, description="My own remote ask",
            location_mode=LocationMode.REMOTE, status=SolidStatus.OPEN,
        )
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "My own remote ask")

    def test_already_bid_solid_excluded(self):
        # Re-bidding is forbidden, so a solid I've bid on is dead on my feed.
        s = self._solid("Already bid on this", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=self.viewer, status=BidStatus.PENDING)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "Already bid on this")

    def test_reopened_after_release_excluded(self):
        # Assigned then released by the asker (bid canceled_by_asker), the solid
        # returns to open — but it must not reappear on the released helper's feed.
        s = self._solid("Reopened after releasing me", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=self.viewer, status=BidStatus.CANCELED_BY_ASKER)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "Reopened after releasing me")

    def test_others_bids_do_not_hide_solid(self):
        # A different user's bid must not remove the solid from my feed.
        other = make_user("other@example.com", "Ozzy Other")
        s = self._solid("Someone else bid here", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=other, status=BidStatus.PENDING)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Someone else bid here")


class FeedNoHomeTests(TestCase):
    def setUp(self):
        self.viewer = make_user("nohome@example.com", "No Home")  # no home_point
        self.poster = make_user("poster@example.com", "Pat Poster")

    def _get(self):
        self.client.login(email="nohome@example.com", password="pw-nohome@example.com")
        return self.client.get(reverse("feed"))

    def test_nudge_shown_and_all_solids_visible(self):
        Solid.objects.create(
            asker=self.poster, description="An in-person ask", location_mode=LocationMode.REQUIRED,
            location_point=NEAR, location_label="Somewhere", status=SolidStatus.OPEN,
        )
        Solid.objects.create(
            asker=self.poster, description="A remote ask", location_mode=LocationMode.REMOTE,
            status=SolidStatus.OPEN,
        )
        resp = self._get()
        self.assertContains(resp, "Set your home location")
        self.assertContains(resp, "An in-person ask")  # shown despite no distance basis
        self.assertContains(resp, "A remote ask")
        self.assertNotContains(resp, "mi away")  # no distances without a home
