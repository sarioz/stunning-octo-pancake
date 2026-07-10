from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, Conversation, Solid, SolidStatus
from .factories import make_user


class WithdrawReopenTests(TestCase):
    """Non-happy-path edges: withdraw solid, reopen (fall-through), withdraw bid."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.other = make_user("other@example.com", "Ora Other")
        self.solid = Solid.objects.create(
            asker=self.asker, description="Move a couch",
            location_mode="required", location_label="Midtown",
        )
        self.bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        self.other_bid = Bid.objects.create(solid=self.solid, bidder=self.other)

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def choose(self):
        """Asker chooses helper's bid → in_progress + conversation; stays logged in as asker."""
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[self.bid.id]))
        return Conversation.objects.get(bid=self.bid)

    # --- withdraw solid ---

    def test_withdraw_open_solid_cascades_bids(self):
        self.login(self.asker)
        self.client.post(reverse("withdraw_solid", args=[self.solid.id]))
        self.solid.refresh_from_db()
        self.bid.refresh_from_db()
        self.other_bid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(self.solid.withdrawn_reason, "asker")
        self.assertIsNotNone(self.solid.withdrawn_at)
        self.assertEqual(self.bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertEqual(self.other_bid.status, BidStatus.ASK_WITHDRAWN)

    def test_withdraw_in_progress_archives_conversation(self):
        convo = self.choose()
        self.client.post(reverse("withdraw_solid", args=[self.solid.id]))
        self.solid.refresh_from_db()
        self.bid.refresh_from_db()
        convo.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(self.bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertIsNotNone(convo.archived_at)

    def test_non_asker_cannot_withdraw(self):
        self.login(self.helper)
        resp = self.client.post(reverse("withdraw_solid", args=[self.solid.id]))
        self.assertEqual(resp.status_code, 403)
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.OPEN)

    def test_cannot_withdraw_resolved_solid(self):
        self.choose()
        self.client.post(reverse("resolve_solid", args=[self.solid.id]), {"actual_hours": "1"})
        self.client.post(reverse("withdraw_solid", args=[self.solid.id]))
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.RESOLVED)

    # --- reopen (fall-through) ---

    def test_reopen_releases_chosen_keeps_others(self):
        convo = self.choose()
        self.client.post(reverse("reopen_solid", args=[self.solid.id]))
        self.solid.refresh_from_db()
        self.bid.refresh_from_db()
        self.other_bid.refresh_from_db()
        convo.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.OPEN)
        self.assertIsNone(self.solid.chosen_bid_id)
        self.assertEqual(self.bid.status, BidStatus.CANCELED_BY_ASKER)
        self.assertEqual(self.other_bid.status, BidStatus.PENDING)
        self.assertIsNotNone(convo.archived_at)

    def test_reopen_requires_in_progress(self):
        self.login(self.asker)  # solid still open
        self.client.post(reverse("reopen_solid", args=[self.solid.id]))
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.OPEN)

    # --- withdraw bid ---

    def test_bidder_withdraws_pending_bid(self):
        self.login(self.other)
        self.client.post(reverse("withdraw_bid", args=[self.other_bid.id]))
        self.other_bid.refresh_from_db()
        self.solid.refresh_from_db()
        self.assertEqual(self.other_bid.status, BidStatus.WITHDRAWN_BY_BIDDER)
        self.assertEqual(self.solid.status, SolidStatus.OPEN)

    def test_bidder_withdraws_chosen_bid_reopens_solid(self):
        convo = self.choose()
        self.client.logout()
        self.login(self.helper)
        self.client.post(reverse("withdraw_bid", args=[self.bid.id]))
        self.bid.refresh_from_db()
        self.solid.refresh_from_db()
        convo.refresh_from_db()
        self.assertEqual(self.bid.status, BidStatus.WITHDRAWN_BY_BIDDER)
        self.assertEqual(self.solid.status, SolidStatus.OPEN)
        self.assertIsNone(self.solid.chosen_bid_id)
        self.assertIsNotNone(convo.archived_at)

    def test_cannot_withdraw_someone_elses_bid(self):
        self.login(self.other)
        resp = self.client.post(reverse("withdraw_bid", args=[self.bid.id]))  # helper's bid
        self.assertEqual(resp.status_code, 403)
        self.bid.refresh_from_db()
        self.assertEqual(self.bid.status, BidStatus.PENDING)
