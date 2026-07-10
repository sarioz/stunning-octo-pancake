from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Bid, Conversation, Solid
from .factories import make_user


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
