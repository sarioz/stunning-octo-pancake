from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Solid, SolidStatus
from .factories import make_user


class BidChooseFlowTests(TestCase):
    """The bid → choose slice: placing a bid, its guards, and the asker choosing one."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.bidder = make_user("bidder@example.com", "Ben Bidder")
        self.solid = Solid.objects.create(
            asker=self.asker,
            description="Help me move a couch",
            location_mode="required",
            location_label="Midtown East",
        )

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def bids_url(self):
        return reverse("place_bid", args=[self.solid.id])

    def test_bidder_can_place_bid(self):
        self.login(self.bidder)
        self.client.post(self.bids_url(), {"note": "I have a truck!"})
        bid = Bid.objects.get(solid=self.solid, bidder=self.bidder)
        self.assertEqual(bid.status, BidStatus.PENDING)
        self.assertEqual(bid.note, "I have a truck!")

    def test_no_rebid(self):
        self.login(self.bidder)
        self.client.post(self.bids_url(), {"note": "first"})
        self.client.post(self.bids_url(), {"note": "second"})
        self.assertEqual(Bid.objects.filter(solid=self.solid, bidder=self.bidder).count(), 1)

    def test_cannot_bid_on_own_solid(self):
        self.login(self.asker)
        resp = self.client.post(self.bids_url(), {"note": "mine"})
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Bid.objects.filter(solid=self.solid).exists())

    def test_non_asker_cannot_choose(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.bidder)
        self.login(self.bidder)
        resp = self.client.post(reverse("choose_bid", args=[bid.id]))
        self.assertEqual(resp.status_code, 403)
        bid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.PENDING)

    def test_asker_chooses_bid_moves_solid_in_progress(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.bidder)
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        self.solid.refresh_from_db()
        bid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.IN_PROGRESS)
        self.assertEqual(self.solid.chosen_bid_id, bid.id)
        self.assertEqual(bid.status, BidStatus.CHOSEN)

    def test_cannot_choose_twice(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.bidder)
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        self.client.post(reverse("choose_bid", args=[bid.id]))  # second attempt is a no-op
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.IN_PROGRESS)

    def test_in_progress_solid_excluded_from_feed(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.bidder)
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        resp = self.client.get(reverse("feed"))
        self.assertNotContains(resp, "Help me move a couch")

    def test_chosen_bid_listed_first(self):
        # Choose the older bid, which the default newest-first order would bury.
        other = make_user("carla@example.com", "Carla Bidder")
        old_bid = Bid.objects.create(solid=self.solid, bidder=self.bidder)
        Bid.objects.create(solid=self.solid, bidder=other)  # newer
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[old_bid.id]))
        content = self.client.get(reverse("solid_detail", args=[self.solid.id])).content.decode()
        self.assertLess(content.index(self.bidder.name), content.index(other.name))
