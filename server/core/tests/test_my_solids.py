from django.test import TestCase
from django.urls import reverse

from core.models import Bid, Solid
from .factories import make_user


class MySolidsTests(TestCase):
    """The My solids dashboard: your asks and the solids you're helping with — only yours."""

    def setUp(self):
        self.me = make_user("me@example.com", "Mia Me")
        self.other = make_user("other@example.com", "Otto Other")
        self.bidder = make_user("bidder@example.com", "Bea Bidder")
        # An ask I posted (open) with one pending bid.
        self.my_open = Solid.objects.create(
            asker=self.me, description="Fix my bike", location_mode="remote"
        )
        Bid.objects.create(solid=self.my_open, bidder=self.bidder)
        # A solid I'm helping with — I bid on someone else's ask.
        self.helping = Solid.objects.create(
            asker=self.other, description="Edit my resume", location_mode="remote"
        )
        Bid.objects.create(solid=self.helping, bidder=self.me)
        # An ask by someone else I have nothing to do with.
        Solid.objects.create(
            asker=self.other, description="Carry boxes", location_mode="remote"
        )

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def test_shows_my_asks_and_my_bids_only(self):
        self.login(self.me)
        resp = self.client.get(reverse("my_solids"))
        self.assertContains(resp, "Fix my bike")     # my ask
        self.assertContains(resp, "Edit my resume")  # helping with
        self.assertNotContains(resp, "Carry boxes")  # unrelated

    def test_open_ask_shows_pending_bid_count(self):
        self.login(self.me)
        resp = self.client.get(reverse("my_solids"))
        self.assertContains(resp, "1</b> bid")

    def test_other_user_does_not_see_my_ask(self):
        self.login(self.other)
        resp = self.client.get(reverse("my_solids"))
        self.assertNotContains(resp, "Fix my bike")
