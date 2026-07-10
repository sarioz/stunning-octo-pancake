from django.test import TestCase
from django.urls import reverse

from core.collectibles import earned_solids
from core.models import Bid, BidStatus, Solid, SolidStatus
from .factories import make_user


class SolidsCollectionTests(TestCase):
    """Platonic-solids collectible: derived earned state + profile rendering."""

    def earned_keys(self, user):
        return {s["key"] for s in earned_solids(user) if s["earned"]}

    def test_new_user_has_only_tetrahedron(self):
        user = make_user("new@example.com", "New User")
        self.assertEqual(self.earned_keys(user), {"tetrahedron"})

    def test_posting_earns_octahedron_bidding_earns_cube(self):
        asker = make_user("asker@example.com", "Ada Asker")
        helper = make_user("helper@example.com", "Hal Helper")
        solid = Solid.objects.create(asker=asker, description="x", location_mode="remote")
        self.assertIn("octahedron", self.earned_keys(asker))
        self.assertNotIn("cube", self.earned_keys(asker))
        Bid.objects.create(solid=solid, bidder=helper)
        self.assertIn("cube", self.earned_keys(helper))

    def test_completions_split_give_and_receive(self):
        asker = make_user("asker@example.com", "Ada Asker")
        helper = make_user("helper@example.com", "Hal Helper")
        solid = Solid.objects.create(
            asker=asker, description="x", location_mode="remote",
            status=SolidStatus.RESOLVED, actual_hours=1,
        )
        Bid.objects.create(solid=solid, bidder=helper, status=BidStatus.FULFILLED)
        self.assertIn("icosahedron", self.earned_keys(asker))     # asker was helped
        self.assertNotIn("dodecahedron", self.earned_keys(asker))
        self.assertIn("dodecahedron", self.earned_keys(helper))   # helper helped someone
        self.assertNotIn("icosahedron", self.earned_keys(helper))

    def test_profile_heading_is_second_person_for_self_only(self):
        me = make_user("me@example.com", "Mia Me")
        other = make_user("other@example.com", "Otto Other")
        self.client.login(email="me@example.com", password="pw-me@example.com")
        self.assertContains(self.client.get(reverse("profile", args=[me.id])), "Your Collection")
        self.assertNotContains(
            self.client.get(reverse("profile", args=[other.id])), "Your Collection"
        )
