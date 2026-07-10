from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import (
    SOLID_DEFAULT_EXPIRY_DAYS,
    SOLID_EXTEND_WINDOW_DAYS,
    Bid,
    BidStatus,
    Solid,
    SolidStatus,
    WithdrawnReason,
)
from .factories import make_user


class ExpiryTests(TestCase):
    """Extend before, repost after, and the sweep that auto-withdraws lapsed asks."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.other = make_user("other@example.com", "Ora Other")

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def make_solid(self, days_left):
        return Solid.objects.create(
            asker=self.asker,
            description="Water my plants",
            location_mode="remote",
            expires_at=timezone.now() + timedelta(days=days_left),
        )

    # --- extend ---

    def test_extend_pushes_expiry_forward(self):
        solid = self.make_solid(days_left=SOLID_EXTEND_WINDOW_DAYS - 1)  # in the window
        self.login(self.asker)
        self.client.post(reverse("extend_solid", args=[solid.id]))
        solid.refresh_from_db()
        expected = timezone.now() + timedelta(days=SOLID_DEFAULT_EXPIRY_DAYS)
        self.assertAlmostEqual(solid.expires_at, expected, delta=timedelta(minutes=1))
        self.assertEqual(solid.status, SolidStatus.OPEN)

    def test_non_asker_cannot_extend(self):
        solid = self.make_solid(days_left=1)
        self.login(self.other)
        resp = self.client.post(reverse("extend_solid", args=[solid.id]))
        self.assertEqual(resp.status_code, 403)

    def test_cannot_extend_lapsed_solid(self):
        solid = self.make_solid(days_left=-1)  # already past expiry
        self.login(self.asker)
        self.client.post(reverse("extend_solid", args=[solid.id]))
        solid.refresh_from_db()
        self.assertTrue(solid.expires_at < timezone.now())  # unchanged; must repost instead

    def test_extend_button_only_inside_window(self):
        near = self.make_solid(days_left=SOLID_EXTEND_WINDOW_DAYS - 1)
        far = self.make_solid(days_left=SOLID_EXTEND_WINDOW_DAYS + 10)
        self.login(self.asker)
        resp = self.client.get(reverse("my_solids"))
        self.assertContains(resp, reverse("extend_solid", args=[near.id]))
        self.assertNotContains(resp, reverse("extend_solid", args=[far.id]))

    # --- repost ---

    def test_repost_clones_a_fresh_open_ask(self):
        solid = self.make_solid(days_left=-1)  # lapsed
        Bid.objects.create(solid=solid, bidder=self.other)  # should NOT carry over
        self.login(self.asker)
        before = Solid.objects.count()
        self.client.post(reverse("repost_solid", args=[solid.id]))
        self.assertEqual(Solid.objects.count(), before + 1)
        clone = Solid.objects.exclude(pk=solid.id).latest("created_at")
        self.assertEqual(clone.status, SolidStatus.OPEN)
        self.assertEqual(clone.description, solid.description)
        self.assertEqual(clone.bids.count(), 0)
        self.assertGreater(clone.expires_at, timezone.now())

    def test_cannot_repost_active_solid(self):
        solid = self.make_solid(days_left=5)  # still live
        self.login(self.asker)
        before = Solid.objects.count()
        self.client.post(reverse("repost_solid", args=[solid.id]))
        self.assertEqual(Solid.objects.count(), before)  # nothing cloned

    def test_non_asker_cannot_repost(self):
        solid = self.make_solid(days_left=-1)
        self.login(self.other)
        resp = self.client.post(reverse("repost_solid", args=[solid.id]))
        self.assertEqual(resp.status_code, 403)

    # --- sweep ---

    def test_sweep_withdraws_lapsed_open_and_cascades_bids(self):
        solid = self.make_solid(days_left=-1)
        bid = Bid.objects.create(solid=solid, bidder=self.other)
        call_command("expire_solids")
        solid.refresh_from_db()
        bid.refresh_from_db()
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.EXPIRED)
        self.assertIsNotNone(solid.withdrawn_at)
        self.assertEqual(bid.status, BidStatus.ASK_WITHDRAWN)

    def test_sweep_leaves_unexpired_open_alone(self):
        future = self.make_solid(days_left=5)  # not yet past expires_at
        call_command("expire_solids")
        future.refresh_from_db()
        self.assertEqual(future.status, SolidStatus.OPEN)

    def test_sweep_exempts_in_progress_even_when_lapsed(self):
        # Past its expiry, but the sweep keys off status, not the date.
        in_prog = self.make_solid(days_left=-1)
        in_prog.status = SolidStatus.IN_PROGRESS
        in_prog.save(update_fields=["status"])
        call_command("expire_solids")
        in_prog.refresh_from_db()
        self.assertEqual(in_prog.status, SolidStatus.IN_PROGRESS)
