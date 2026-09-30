from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Solid, SolidStatus
from .factories import make_user

PRECISE = "365, 5th Avenue, Midtown South, Manhattan, New York, New York, 10016, USA"


class PreciseLocationVisibilityTests(TestCase):
    """The exact start address is private to the asker — even the chosen helper sees only
    the coarse public label until the asker shares it in the conversation."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.stranger = make_user("stranger@example.com", "Sam Stranger")
        self.solid = Solid.objects.create(
            asker=self.asker,
            description="Help me move a couch",
            location_mode="required",
            location_label="Manhattan",  # public coarse
            location_point=Point(-73.98363927, 40.74851885, srid=4326),
            location_precise_note=PRECISE,  # private precise
        )
        self.bid = Bid.objects.create(solid=self.solid, bidder=self.helper)

    def _detail(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("solid_detail", args=[self.solid.id]))

    def _choose(self):
        self.solid.chosen_bid = self.bid
        self.solid.status = SolidStatus.IN_PROGRESS
        self.solid.save()
        self.bid.status = BidStatus.CHOSEN
        self.bid.save()

    def test_asker_sees_precise(self):
        self.assertContains(self._detail(self.asker), PRECISE)

    def test_stranger_sees_only_coarse(self):
        resp = self._detail(self.stranger)
        self.assertNotContains(resp, PRECISE)
        self.assertContains(resp, "Manhattan")

    def test_unchosen_bidder_sees_only_coarse(self):
        resp = self._detail(self.helper)  # bid still pending
        self.assertNotContains(resp, PRECISE)

    def test_chosen_helper_does_not_see_precise(self):
        # Choosing a bid no longer auto-reveals the exact spot — the asker shares it in chat.
        self._choose()
        resp = self._detail(self.helper)
        self.assertNotContains(resp, PRECISE)
        self.assertContains(resp, "Manhattan")  # still sees the coarse label

    def test_precise_notice_shown_to_asker_while_open(self):
        resp = self._detail(self.asker)
        self.assertContains(resp, "Only you can see the exact start location")
