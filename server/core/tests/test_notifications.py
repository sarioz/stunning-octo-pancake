from django.test import TestCase
from django.urls import reverse

from core.models import (
    Bid,
    BidStatus,
    Conversation,
    LocationMode,
    Notification,
    NotificationType,
    Solid,
    SolidStatus,
    _NOTIFICATION_TEMPLATES,
)
from core.views import notify

from .factories import make_user


def _remote_solid(asker, description, **extra):
    return Solid.objects.create(
        asker=asker, description=description,
        location_mode=LocationMode.REMOTE, status=SolidStatus.OPEN, **extra,
    )


def _in_progress(asker, helper, description="Help me move"):
    """A solid with `helper`'s bid chosen (in_progress) built directly, bypassing the
    choose view so no bid_chosen notification is emitted by the fixture itself."""
    solid = _remote_solid(asker, description)
    bid = Bid.objects.create(solid=solid, bidder=helper, status=BidStatus.CHOSEN)
    solid.status = SolidStatus.IN_PROGRESS
    solid.chosen_bid = bid
    solid.save()
    convo = Conversation.objects.create(bid=bid, solid=solid, asker=asker, helper=helper)
    return solid, bid, convo


class EmissionTests(TestCase):
    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hank Helper")

    def _login(self, user):
        self.client.login(email=user.email, password="pw-" + user.email)

    def test_bid_placed_notifies_asker(self):
        solid = _remote_solid(self.asker, "Proofread my essay")
        self._login(self.helper)
        self.client.post(reverse("place_bid", args=[solid.id]), {"note": "happy to help"})
        n = Notification.objects.get(recipient=self.asker)
        self.assertEqual(n.type, NotificationType.BID_PLACED)
        self.assertEqual(n.actor_id, self.helper.id)
        self.assertEqual(n.solid_id, solid.id)

    def test_bid_chosen_notifies_bidder_with_conversation(self):
        solid = _remote_solid(self.asker, "Dog walk Sat")
        bid = Bid.objects.create(solid=solid, bidder=self.helper, status=BidStatus.PENDING)
        self._login(self.asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        n = Notification.objects.get(recipient=self.helper)
        self.assertEqual(n.type, NotificationType.BID_CHOSEN)
        self.assertEqual(n.actor_id, self.asker.id)
        self.assertIsNotNone(n.conversation_id)  # deep-links into the thread

    def test_solid_fulfilled_notifies_helper(self):
        solid, bid, _ = _in_progress(self.asker, self.helper)
        self._login(self.asker)
        self.client.post(reverse("resolve_solid", args=[solid.id]), {"actual_hours": "2.5"})
        n = Notification.objects.get(recipient=self.helper)
        self.assertEqual(n.type, NotificationType.SOLID_FULFILLED)
        # The asker resolving their own solid must not notify themselves.
        self.assertFalse(Notification.objects.filter(recipient=self.asker).exists())

    def test_ask_withdrawn_notifies_chosen_bidder(self):
        solid, bid, _ = _in_progress(self.asker, self.helper)
        self._login(self.asker)
        self.client.post(reverse("withdraw_solid", args=[solid.id]))
        n = Notification.objects.get(recipient=self.helper)
        self.assertEqual(n.type, NotificationType.ASK_WITHDRAWN)

    def test_withdraw_open_ask_notifies_nobody(self):
        # Pending bidders stay silent — withdrawing an open ask notifies no one.
        solid = _remote_solid(self.asker, "Nobody chosen")
        Bid.objects.create(solid=solid, bidder=self.helper, status=BidStatus.PENDING)
        self._login(self.asker)
        self.client.post(reverse("withdraw_solid", args=[solid.id]))
        self.assertEqual(Notification.objects.count(), 0)

    def test_reopen_notifies_released_bidder(self):
        solid, bid, _ = _in_progress(self.asker, self.helper)
        self._login(self.asker)
        self.client.post(reverse("reopen_solid", args=[solid.id]))
        n = Notification.objects.get(recipient=self.helper)
        self.assertEqual(n.type, NotificationType.ASK_REOPENED)

    def test_chosen_bid_withdrawn_notifies_asker(self):
        solid, bid, _ = _in_progress(self.asker, self.helper)
        self._login(self.helper)
        self.client.post(reverse("withdraw_bid", args=[bid.id]))
        n = Notification.objects.get(recipient=self.asker)
        self.assertEqual(n.type, NotificationType.BID_WITHDRAWN)

    def test_pending_bid_withdrawn_notifies_nobody(self):
        solid = _remote_solid(self.asker, "Still open")
        bid = Bid.objects.create(solid=solid, bidder=self.helper, status=BidStatus.PENDING)
        self._login(self.helper)
        self.client.post(reverse("withdraw_bid", args=[bid.id]))
        self.assertEqual(Notification.objects.count(), 0)


class SilenceTests(TestCase):
    """Cascades that reuse the transitions must NOT emit notifications: blocks are silent
    by design, and moderator/deactivation takedowns run through the _apply_* helpers, which
    have no notify calls (only the user-action views do)."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hank Helper")

    def test_block_cascade_is_silent(self):
        solid, bid, _ = _in_progress(self.asker, self.helper)
        self.client.login(email=self.asker.email, password="pw-" + self.asker.email)
        self.client.post(reverse("block_user", args=[self.helper.id]))
        self.assertEqual(Notification.objects.count(), 0)

    def test_moderator_suspension_is_silent(self):
        from django.utils import timezone

        from core.views import deactivate_user

        _in_progress(self.asker, self.helper)  # asker has a live in_progress ask
        deactivate_user(self.asker, timezone.now(), by_admin=True)  # withdraws it via cascade
        self.assertEqual(Notification.objects.count(), 0)

    def test_notify_never_targets_self(self):
        self.assertIsNone(
            notify(self.asker, NotificationType.SOLID_FULFILLED, actor=self.asker)
        )


class CopyTests(TestCase):
    def test_copy_mapping_is_total(self):
        # Guards the design decision: every type has copy, no silent fallback string.
        self.assertEqual(set(_NOTIFICATION_TEMPLATES), set(NotificationType))

    def test_every_type_renders_without_keyerror(self):
        asker = make_user("a@example.com", "Ada")
        helper = make_user("h@example.com", "Hank")
        solid = _remote_solid(asker, "A quite long ask description " * 4)
        for t in NotificationType:
            n = Notification(recipient=helper, actor=asker, type=t, solid=solid)
            self.assertTrue(n.message)  # non-empty, no exception
            self.assertLessEqual(len(n._desc()), 61)  # truncated with ellipsis


class BadgeAndPageTests(TestCase):
    def setUp(self):
        self.user = make_user("u@example.com", "Uma User")
        self.other = make_user("o@example.com", "Ozzy Other")
        self.client.login(email="u@example.com", password="pw-u@example.com")

    def _make(self, **extra):
        solid = _remote_solid(self.other, "Something")
        return Notification.objects.create(
            recipient=self.user, actor=self.other,
            type=NotificationType.BID_PLACED, solid=solid, **extra,
        )

    def test_unread_count_in_context(self):
        self._make(); self._make()
        resp = self.client.get(reverse("feed"))
        self.assertEqual(resp.context["notification_unread_count"], 2)

    def test_visiting_page_marks_all_read(self):
        self._make(); self._make()
        resp = self.client.get(reverse("notifications"))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            Notification.objects.filter(recipient=self.user, read_at__isnull=True).exists()
        )
        # Badge clears on the next page load.
        self.assertEqual(self.client.get(reverse("feed")).context["notification_unread_count"], 0)

    def test_page_shows_message_and_deep_link(self):
        solid = _remote_solid(self.other, "Walk my dog")
        bid = Bid.objects.create(solid=solid, bidder=self.user, status=BidStatus.CHOSEN)
        convo = Conversation.objects.create(bid=bid, solid=solid, asker=self.other, helper=self.user)
        Notification.objects.create(
            recipient=self.user, actor=self.other, type=NotificationType.BID_CHOSEN,
            solid=solid, bid=bid, conversation=convo,
        )
        resp = self.client.get(reverse("notifications"))
        self.assertContains(resp, "chose your bid")
        self.assertContains(resp, reverse("conversation", args=[convo.id]))

    def test_unread_count_endpoint(self):
        self._make(); self._make()
        resp = self.client.get(reverse("notifications_unread_count"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 2)
        # After the page marks them read, the poll endpoint reflects zero.
        self.client.get(reverse("notifications"))
        self.assertEqual(
            self.client.get(reverse("notifications_unread_count")).json()["count"], 0
        )

    def test_unread_count_endpoint_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("notifications_unread_count"))
        self.assertEqual(resp.status_code, 302)  # redirected to login, no count leaked

    def test_only_own_notifications_visible(self):
        othersolid = _remote_solid(self.user, "Mine")
        Notification.objects.create(
            recipient=self.other, actor=self.user,
            type=NotificationType.BID_PLACED, solid=othersolid,
        )
        resp = self.client.get(reverse("notifications"))
        self.assertContains(resp, "No notifications yet")
