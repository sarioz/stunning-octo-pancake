from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Conversation, Solid, SolidStatus
from .factories import make_user


class ResolveFlowTests(TestCase):
    """The resolve slice: asker records hours, solid → resolved, bids settle, grace opens."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.other = make_user("other@example.com", "Ora Other")
        self.solid = Solid.objects.create(
            asker=self.asker,
            description="Assemble a bookshelf",
            location_mode="required",
            location_label="Queens",
        )
        self.chosen = Bid.objects.create(solid=self.solid, bidder=self.helper)
        self.pending = Bid.objects.create(solid=self.solid, bidder=self.other)

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def move_in_progress(self):
        """Asker chooses the helper's bid; stays logged in as asker."""
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[self.chosen.id]))

    def resolve(self, hours):
        return self.client.post(
            reverse("resolve_solid", args=[self.solid.id]), {"actual_hours": hours}
        )

    def test_asker_resolves_happy_path(self):
        self.move_in_progress()
        self.resolve("2.5")
        self.solid.refresh_from_db()
        self.chosen.refresh_from_db()
        self.pending.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.RESOLVED)
        self.assertEqual(str(self.solid.actual_hours), "2.50")
        self.assertIsNotNone(self.solid.resolved_at)
        self.assertEqual(self.chosen.status, BidStatus.FULFILLED)
        self.assertEqual(self.pending.status, BidStatus.ASK_RESOLVED_BY_ANOTHER)
        convo = Conversation.objects.get(bid=self.chosen)
        self.assertIsNotNone(convo.grace_until)
        self.assertTrue(convo.is_writable())  # still writable within the grace window

    def test_non_asker_cannot_resolve(self):
        self.move_in_progress()
        self.client.logout()
        self.login(self.helper)
        resp = self.resolve("1")
        self.assertEqual(resp.status_code, 403)
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.IN_PROGRESS)

    def test_cannot_resolve_open_solid(self):
        self.login(self.asker)  # solid is still open — no bid chosen
        self.resolve("1")
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.OPEN)

    def test_resolve_requires_positive_hours(self):
        self.move_in_progress()
        self.resolve("0")
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.IN_PROGRESS)
        self.client.post(reverse("resolve_solid", args=[self.solid.id]), {})  # missing hours
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.IN_PROGRESS)

    def test_resolved_is_terminal(self):
        self.move_in_progress()
        self.resolve("3")
        self.resolve("9")  # second attempt is rejected (no longer in_progress)
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.RESOLVED)
        self.assertEqual(str(self.solid.actual_hours), "3.00")
