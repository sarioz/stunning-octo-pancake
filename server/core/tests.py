from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .collectibles import earned_solids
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


class UserInitialsTests(TestCase):
    def test_initials(self):
        cases = {"Jordan Rivera": "JR", "Mara": "M", "ada b c lovelace": "AL"}
        for name, expected in cases.items():
            self.assertEqual(make_user(name + "@x.com", name).initials, expected)


class AvatarRenderTests(TestCase):
    def test_topbar_avatar_shows_initials(self):
        make_user("jordan@example.com", "Jordan Rivera")
        self.client.login(email="jordan@example.com", password="pw-jordan@example.com")
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'class="avatar"')
        self.assertContains(resp, ">JR<")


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


class SignupTests(TestCase):
    def test_signup_saves_home_and_linkedin(self):
        self.client.post(
            reverse("signup"),
            {
                "name": "New User",
                "email": "new@example.com",
                "password": "brave-otter-92",
                "date_of_birth": "1990-05-01",
                "home_label": "The Greater New York Area",
                "linkedin_url": "https://linkedin.com/in/new",
                "agree_18": "on",
                "agree_no_money": "on",
            },
        )
        user = User.objects.get(email="new@example.com")
        self.assertEqual(user.home_label, "The Greater New York Area")
        self.assertEqual(user.linkedin_url, "https://linkedin.com/in/new")
        self.assertEqual(user.birth_year, 1990)

    def test_signup_shows_visibility_notice(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, "Shown to all signed-in members")


class ProfileTests(TestCase):
    """Public profile: derived history stats, visible to signed-in members, no private data."""

    def setUp(self):
        self.viewer = make_user("viewer@example.com", "Val Viewer")
        self.subject = make_user("subject@example.com", "Sue Subject")
        self.host = make_user("host@example.com", "Hank Host")
        # Subject completed two solids for others (fulfilled bids on resolved solids).
        for hrs in (2, 3):
            s = Solid.objects.create(
                asker=self.host, description="a task", location_mode="remote",
                status=SolidStatus.RESOLVED, actual_hours=hrs,
            )
            Bid.objects.create(solid=s, bidder=self.subject, status=BidStatus.FULFILLED)
        # Subject asked one resolved solid.
        Solid.objects.create(
            asker=self.subject, description="my resolved ask", location_mode="remote",
            status=SolidStatus.RESOLVED, actual_hours=3,
        )

    def get_profile(self):
        self.client.login(email="viewer@example.com", password="pw-viewer@example.com")
        return self.client.get(reverse("profile", args=[self.subject.id]))

    def test_history_stats(self):
        resp = self.get_profile()
        self.assertContains(resp, "Sue Subject")
        self.assertEqual(resp.context["completed_count"], 2)
        self.assertEqual(resp.context["completed_hours"], 5)
        self.assertEqual(resp.context["resolved_count"], 1)
        self.assertEqual(resp.context["resolved_hours"], 3)

    def test_profile_hides_email(self):
        resp = self.get_profile()
        self.assertNotContains(resp, "subject@example.com")

    def test_profile_requires_login(self):
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertEqual(resp.status_code, 302)

    def test_self_flag(self):
        self.client.login(email="subject@example.com", password="pw-subject@example.com")
        resp = self.client.get(reverse("profile", args=[self.subject.id]))
        self.assertTrue(resp.context["is_self"])


class ProfileEditTests(TestCase):
    def setUp(self):
        self.user = make_user("uma@example.com", "Uma User")
        self.assertTrue(self.client.login(email="uma@example.com", password="pw-uma@example.com"))

    def test_edit_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("edit_profile"))
        self.assertEqual(resp.status_code, 302)

    def test_update_home_and_linkedin(self):
        self.client.post(
            reverse("edit_profile"),
            {
                "name": "Uma User",
                "home_label": "The Greater Boston Area",
                "linkedin_url": "https://linkedin.com/in/uma",
            },
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.home_label, "The Greater Boston Area")
        self.assertEqual(self.user.linkedin_url, "https://linkedin.com/in/uma")
        prof = self.client.get(reverse("profile", args=[self.user.id]))
        self.assertContains(prof, "The Greater Boston Area")

    def test_blank_optional_fields_store_null(self):
        self.user.home_label = "somewhere"
        self.user.linkedin_url = "https://example.com/x"
        self.user.save()
        self.client.post(
            reverse("edit_profile"),
            {"name": "Uma User", "home_label": "", "linkedin_url": ""},
        )
        self.user.refresh_from_db()
        self.assertIsNone(self.user.home_label)
        self.assertIsNone(self.user.linkedin_url)


class AccountMenuTests(TestCase):
    def setUp(self):
        make_user("mia@example.com", "Mia Me")
        self.assertTrue(self.client.login(email="mia@example.com", password="pw-mia@example.com"))

    def test_menu_shows_identity_and_logout(self):
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'id="user-menu"')
        self.assertContains(resp, "mia@example.com")
        self.assertContains(resp, reverse("logout"))

    def test_logout_from_menu_still_works(self):
        self.client.post(reverse("logout"))
        resp = self.client.get(reverse("feed"))
        self.assertEqual(resp.status_code, 302)  # logged out → login redirect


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
