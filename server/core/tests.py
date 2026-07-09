from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Bid, BidStatus, Conversation, Solid, SolidStatus, User


def make_user(email, name, **extra):
    return User.objects.create_user(
        email=email,
        password="pw-" + email,
        name=name,
        birth_year=1990,
        adult_verified_at=timezone.now(),
        no_money_agreed_at=timezone.now(),
        **extra,
    )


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


class MessagingFlowTests(TestCase):
    """The messaging slice: choosing unlocks a thread; posting, read markers, and access."""

    def setUp(self):
        self.asker = make_user("asker@example.com", "Ada Asker")
        self.helper = make_user("helper@example.com", "Hal Helper")
        self.stranger = make_user("stranger@example.com", "Sam Stranger")
        self.solid = Solid.objects.create(
            asker=self.asker,
            description="Water my plants",
            location_mode="required",
            location_label="Brooklyn",
        )
        self.bid = Bid.objects.create(solid=self.solid, bidder=self.helper)

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password="pw-" + user.email))

    def choose(self):
        """Asker chooses the pending bid, unlocking the conversation."""
        self.login(self.asker)
        self.client.post(reverse("choose_bid", args=[self.bid.id]))
        self.client.logout()
        return Conversation.objects.get(bid=self.bid)

    def test_choosing_creates_conversation(self):
        convo = self.choose()
        self.assertEqual(convo.asker_id, self.asker.id)
        self.assertEqual(convo.helper_id, self.helper.id)
        self.assertEqual(convo.solid_id, self.solid.id)

    def test_stranger_cannot_view_conversation(self):
        convo = self.choose()
        self.login(self.stranger)
        resp = self.client.get(reverse("conversation", args=[convo.id]))
        self.assertEqual(resp.status_code, 404)

    def test_participant_can_post_message(self):
        convo = self.choose()
        self.login(self.helper)
        self.client.post(reverse("post_message", args=[convo.id]), {"body": "On my way!"})
        convo.refresh_from_db()
        self.assertEqual(convo.messages.count(), 1)
        self.assertIsNotNone(convo.last_message_at)
        self.assertIsNotNone(convo.helper_last_read_at)  # sender read their own message

    def test_stranger_cannot_post(self):
        convo = self.choose()
        self.login(self.stranger)
        resp = self.client.post(reverse("post_message", args=[convo.id]), {"body": "hi"})
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(convo.messages.count(), 0)

    def test_empty_message_rejected(self):
        convo = self.choose()
        self.login(self.helper)
        self.client.post(reverse("post_message", args=[convo.id]), {"body": "   "})
        self.assertEqual(convo.messages.count(), 0)

    def test_unread_flag_then_read_advance(self):
        convo = self.choose()
        self.login(self.helper)
        self.client.post(reverse("post_message", args=[convo.id]), {"body": "hello"})
        self.client.logout()
        convo.refresh_from_db()
        self.assertTrue(convo.unread_for(self.asker))
        self.assertFalse(convo.unread_for(self.helper))
        # Asker opens the thread → read marker advances → no longer unread.
        self.login(self.asker)
        self.client.get(reverse("conversation", args=[convo.id]))
        convo.refresh_from_db()
        self.assertFalse(convo.unread_for(self.asker))

    def test_read_only_conversation_rejects_post(self):
        convo = self.choose()
        convo.archived_at = timezone.now()
        convo.save(update_fields=["archived_at"])
        self.login(self.helper)
        self.client.post(reverse("post_message", args=[convo.id]), {"body": "too late"})
        self.assertEqual(convo.messages.count(), 0)

    def test_inbox_shows_other_party(self):
        self.choose()
        self.login(self.helper)
        resp = self.client.get(reverse("inbox"))
        self.assertContains(resp, self.asker.name)

    # --- live update (polling / AJAX) ---

    def test_feed_returns_new_messages_and_respects_cursor(self):
        convo = self.choose()
        self.login(self.helper)
        self.client.post(
            reverse("post_message", args=[convo.id]),
            {"body": "first"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        # The other participant polls with no cursor → sees the message (not theirs).
        self.login(self.asker)
        data = self.client.get(reverse("messages_feed", args=[convo.id])).json()
        self.assertEqual(len(data["messages"]), 1)
        self.assertFalse(data["messages"][0]["mine"])
        cursor = data["messages"][0]["created_at"]
        # Polling again with that cursor returns nothing new.
        again = self.client.get(reverse("messages_feed", args=[convo.id]), {"after": cursor})
        self.assertEqual(len(again.json()["messages"]), 0)

    def test_feed_is_participant_only(self):
        convo = self.choose()
        self.login(self.stranger)
        resp = self.client.get(reverse("messages_feed", args=[convo.id]))
        self.assertEqual(resp.status_code, 404)

    def test_ajax_post_returns_message_json(self):
        convo = self.choose()
        self.login(self.helper)
        resp = self.client.post(
            reverse("post_message", args=[convo.id]),
            {"body": "hi there"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 200)
        msg = resp.json()["message"]
        self.assertEqual(msg["body"], "hi there")
        self.assertTrue(msg["mine"])

    def test_ajax_post_read_only_returns_409(self):
        convo = self.choose()
        convo.archived_at = timezone.now()
        convo.save(update_fields=["archived_at"])
        self.login(self.helper)
        resp = self.client.post(
            reverse("post_message", args=[convo.id]),
            {"body": "too late"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(convo.messages.count(), 0)
