from datetime import timedelta

from django.db import connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Bid, BidStatus, Conversation, LocationMode, Solid, SolidStatus
from core.views import _apply_withdraw_bid, _apply_withdraw_solid
from .factories import make_user


def _login(client, user):
    assert client.login(email=user.email, password="pw-" + user.email)


def _for_update_count(ctx):
    return sum("FOR UPDATE" in q["sql"] for q in ctx.captured_queries)


class TransitionsLockRowsTests(TestCase):
    """Each state transition row-locks before re-checking state, so concurrent requests
    serialize instead of acting on a stale read. (A true two-connection race can't run
    inside TestCase's wrapping transaction; asserting the lock is taken guards the fix.)"""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.solid = Solid.objects.create(
            asker=self.asker, description="Move a couch", location_mode=LocationMode.REMOTE
        )

    def _post_locks(self, user, url, data=None):
        _login(self.client, user)
        with CaptureQueriesContext(connection) as ctx:
            self.client.post(url, data or {})
        return _for_update_count(ctx)

    def _chosen(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        _login(self.client, self.asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        return bid

    def test_place_bid_locks(self):
        url = reverse("place_bid", args=[self.solid.id])
        self.assertGreater(self._post_locks(self.helper, url, {"note": "hi"}), 0)

    def test_choose_locks(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        self.assertGreater(self._post_locks(self.asker, reverse("choose_bid", args=[bid.id])), 0)

    def test_resolve_reopen_withdraw_extend_lock(self):
        self._chosen()
        url = reverse("resolve_solid", args=[self.solid.id])
        self.assertGreater(self._post_locks(self.asker, url, {"actual_hours": "1"}), 0)
        for name in ("reopen_solid", "withdraw_solid", "extend_solid"):
            url = reverse(name, args=[self.solid.id])
            self.assertGreater(self._post_locks(self.asker, url), 0, name)

    def test_withdraw_bid_locks(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        self.assertGreater(self._post_locks(self.helper, reverse("withdraw_bid", args=[bid.id])), 0)

    def test_post_message_locks(self):
        bid = self._chosen()
        convo = Conversation.objects.get(bid=bid)
        url = reverse("post_message", args=[convo.id])
        self.assertGreater(self._post_locks(self.helper, url, {"body": "hi"}), 0)


class SecondChooseRejectedTests(TestCase):
    def test_choosing_a_second_bid_is_rejected(self):
        asker = make_user("asker@example.com", "Ada Asker")
        first = make_user("first@example.com", "Fay First")
        second = make_user("second@example.com", "Sid Second")
        solid = Solid.objects.create(
            asker=asker, description="Walk my dog", location_mode=LocationMode.REMOTE
        )
        b1 = Bid.objects.create(solid=solid, bidder=first)
        b2 = Bid.objects.create(solid=solid, bidder=second)
        _login(self.client, asker)
        self.client.post(reverse("choose_bid", args=[b1.id]))
        self.client.post(reverse("choose_bid", args=[b2.id]))
        b1.refresh_from_db(); b2.refresh_from_db(); solid.refresh_from_db()
        self.assertEqual(solid.chosen_bid_id, b1.id)
        self.assertEqual(b2.status, BidStatus.PENDING)
        self.assertEqual(Conversation.objects.filter(solid=solid).count(), 1)


class StaleObjectRecheckTests(TestCase):
    """The shared helpers re-read under the lock, so a caller holding a stale object (the
    shape of a lost race) can't clobber a transition that already happened."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.solid = Solid.objects.create(
            asker=self.asker, description="Move a couch", location_mode=LocationMode.REMOTE
        )

    def test_withdraw_bid_skips_bid_that_already_ended(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        stale = Bid.objects.get(pk=bid.pk)  # still reads PENDING
        Bid.objects.filter(pk=bid.pk).update(status=BidStatus.ASK_RESOLVED_BY_ANOTHER)
        with transaction.atomic():
            applied, was_chosen = _apply_withdraw_bid(stale, timezone.now())
        self.assertEqual((applied, was_chosen), (False, False))
        bid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.ASK_RESOLVED_BY_ANOTHER)  # not overwritten

    def test_withdraw_solid_skips_solid_that_already_resolved(self):
        stale = Solid.objects.get(pk=self.solid.pk)  # still reads OPEN
        Solid.objects.filter(pk=self.solid.pk).update(
            status=SolidStatus.RESOLVED, actual_hours=1
        )
        with transaction.atomic():
            self.assertIsNone(_apply_withdraw_solid(stale, timezone.now()))
        self.solid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.RESOLVED)  # terminal stays terminal


class LapsedAskTests(TestCase):
    """An open ask past expires_at (awaiting the sweep) is presented as expired: no new
    bids, and the asker can't choose one — behavior mustn't hinge on sweep timing."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.solid = Solid.objects.create(
            asker=self.asker, description="Water my plants", location_mode=LocationMode.REMOTE,
            expires_at=timezone.now() - timedelta(hours=1),
        )

    def test_cannot_bid_on_lapsed_ask(self):
        _login(self.client, self.helper)
        resp = self.client.get(reverse("solid_detail", args=[self.solid.id]))
        self.assertNotContains(resp, reverse("place_bid", args=[self.solid.id]))  # no form
        self.client.post(reverse("place_bid", args=[self.solid.id]), {"note": "me!"})
        self.assertFalse(Bid.objects.filter(solid=self.solid).exists())

    def test_cannot_choose_on_lapsed_ask(self):
        bid = Bid.objects.create(solid=self.solid, bidder=self.helper)
        _login(self.client, self.asker)
        resp = self.client.get(reverse("solid_detail", args=[self.solid.id]))
        self.assertNotContains(resp, reverse("choose_bid", args=[bid.id]))  # no button
        self.client.post(reverse("choose_bid", args=[bid.id]))
        self.solid.refresh_from_db(); bid.refresh_from_db()
        self.assertEqual(self.solid.status, SolidStatus.OPEN)
        self.assertEqual(bid.status, BidStatus.PENDING)
        self.assertFalse(Conversation.objects.filter(solid=self.solid).exists())
