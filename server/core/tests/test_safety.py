from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Bid,
    BidStatus,
    Conversation,
    LocationMode,
    Message,
    Report,
    ReportReason,
    Solid,
    SolidStatus,
    UserBlock,
    WithdrawnReason,
)
from .factories import make_user


def _remote_solid(asker, description):
    return Solid.objects.create(
        asker=asker,
        description=description,
        location_mode=LocationMode.REMOTE,
        status=SolidStatus.OPEN,
    )


def _choose(asker, helper, description="Help me move"):
    """Post a remote solid by `asker`, have `helper` bid, and choose it — returning
    (solid, bid, conversation) in the in_progress state."""
    solid = _remote_solid(asker, description)
    bid = Bid.objects.create(solid=solid, bidder=helper, status=BidStatus.PENDING)
    solid.status = SolidStatus.IN_PROGRESS
    solid.chosen_bid = bid
    solid.save()
    bid.status = BidStatus.CHOSEN
    bid.save()
    convo = Conversation.objects.create(bid=bid, solid=solid, asker=asker, helper=helper)
    return solid, bid, convo


class BlockCascadeTests(TestCase):
    def setUp(self):
        self.asker = make_user("asker", "Ada Asker")
        self.helper = make_user("helper", "Hank Helper")

    def _login(self, who):
        self.client.login(username=who.username, password="pw-" + who.username)

    def test_asker_blocks_helper_releases_chosen_bid(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._login(self.asker)
        self.client.post(reverse("block_user", args=[self.helper.id]))

        bid.refresh_from_db(); solid.refresh_from_db(); convo.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.CANCELED_BY_ASKER)  # blocker is the asker
        self.assertEqual(solid.status, SolidStatus.OPEN)
        self.assertIsNone(solid.chosen_bid_id)
        self.assertIsNotNone(convo.archived_at)

    def test_helper_blocks_asker_retracts_as_bidder(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._login(self.helper)
        self.client.post(reverse("block_user", args=[self.asker.id]))

        bid.refresh_from_db(); solid.refresh_from_db(); convo.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.WITHDRAWN_BY_BIDDER)  # blocker is the bidder
        self.assertEqual(solid.status, SolidStatus.OPEN)
        self.assertIsNotNone(convo.archived_at)

    def test_pending_bid_severed(self):
        solid = _remote_solid(self.asker, "Proofread")
        bid = Bid.objects.create(solid=solid, bidder=self.helper, status=BidStatus.PENDING)
        self._login(self.asker)
        self.client.post(reverse("block_user", args=[self.helper.id]))
        bid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.CANCELED_BY_ASKER)

    def test_block_severs_all_arrangements_both_roles(self):
        # A chose H on S1 (A=asker); H chose A on S2 (A=bidder). One block ends both.
        s1, b1, c1 = _choose(self.asker, self.helper, "A needs help")
        s2, b2, c2 = _choose(self.helper, self.asker, "H needs help")
        self._login(self.asker)
        self.client.post(reverse("block_user", args=[self.helper.id]))

        b1.refresh_from_db(); s1.refresh_from_db(); c1.refresh_from_db()
        b2.refresh_from_db(); s2.refresh_from_db(); c2.refresh_from_db()
        self.assertEqual(b1.status, BidStatus.CANCELED_BY_ASKER)     # A is asker on S1
        self.assertEqual(b2.status, BidStatus.WITHDRAWN_BY_BIDDER)   # A is bidder on S2
        self.assertEqual(s1.status, SolidStatus.OPEN)
        self.assertEqual(s2.status, SolidStatus.OPEN)
        self.assertIsNotNone(c1.archived_at)
        self.assertIsNotNone(c2.archived_at)

    def test_resolved_history_untouched_by_block(self):
        solid = _remote_solid(self.asker, "Already done")
        bid = Bid.objects.create(solid=solid, bidder=self.helper, status=BidStatus.FULFILLED)
        solid.status = SolidStatus.RESOLVED
        solid.actual_hours = 2
        solid.save()
        self._login(self.asker)
        self.client.post(reverse("block_user", args=[self.helper.id]))
        bid.refresh_from_db(); solid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.FULFILLED)  # terminal history preserved
        self.assertEqual(solid.status, SolidStatus.RESOLVED)

    def test_block_is_idempotent(self):
        self._login(self.asker)
        url = reverse("block_user", args=[self.helper.id])
        self.client.post(url)
        self.client.post(url)  # second time: no duplicate row, no error
        self.assertEqual(
            UserBlock.objects.filter(blocker=self.asker, blocked=self.helper).count(), 1
        )

    def test_cannot_block_self(self):
        self._login(self.asker)
        resp = self.client.post(reverse("block_user", args=[self.asker.id]))
        self.assertEqual(resp.status_code, 403)

    def test_unblock_removes_row_but_not_arrangement(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._login(self.asker)
        self.client.post(reverse("block_user", args=[self.helper.id]))
        self.client.post(reverse("unblock_user", args=[self.helper.id]))
        self.assertFalse(
            UserBlock.objects.filter(blocker=self.asker, blocked=self.helper).exists()
        )
        bid.refresh_from_db(); solid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.CANCELED_BY_ASKER)  # stays terminal
        self.assertEqual(solid.status, SolidStatus.OPEN)


class BlockVisibilityTests(TestCase):
    def setUp(self):
        self.viewer = make_user("viewer", "Val Viewer")  # no home → remote feed
        self.poster = make_user("poster", "Pat Poster")

    def _login_viewer(self):
        self.client.login(username="viewer", password="pw-viewer")

    def test_feed_hides_when_viewer_blocked_poster(self):
        _remote_solid(self.poster, "Walk my dog")
        UserBlock.objects.create(blocker=self.viewer, blocked=self.poster)
        self._login_viewer()
        resp = self.client.get(reverse("feed"))
        self.assertNotContains(resp, "Walk my dog")

    def test_feed_hides_when_poster_blocked_viewer(self):
        # Symmetric: a block by the poster also hides their solid from the viewer.
        _remote_solid(self.poster, "Walk my dog")
        UserBlock.objects.create(blocker=self.poster, blocked=self.viewer)
        self._login_viewer()
        resp = self.client.get(reverse("feed"))
        self.assertNotContains(resp, "Walk my dog")

    def test_solid_detail_404_when_walled(self):
        solid = _remote_solid(self.poster, "Walk my dog")
        UserBlock.objects.create(blocker=self.poster, blocked=self.viewer)
        self._login_viewer()
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertEqual(resp.status_code, 404)

    def test_place_bid_404_when_walled(self):
        solid = _remote_solid(self.poster, "Walk my dog")
        UserBlock.objects.create(blocker=self.viewer, blocked=self.poster)
        self._login_viewer()
        resp = self.client.post(reverse("place_bid", args=[solid.id]), {"note": "hi"})
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(Bid.objects.filter(solid=solid, bidder=self.viewer).exists())

    def test_profile_blocked_by_them_404s(self):
        UserBlock.objects.create(blocker=self.poster, blocked=self.viewer)
        self._login_viewer()
        resp = self.client.get(reverse("profile", args=[self.poster.id]))
        self.assertEqual(resp.status_code, 404)

    def test_profile_i_blocked_shows_blocked_state(self):
        UserBlock.objects.create(blocker=self.viewer, blocked=self.poster)
        self._login_viewer()
        resp = self.client.get(reverse("profile", args=[self.poster.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "You've blocked")
        self.assertContains(resp, reverse("unblock_user", args=[self.poster.id]))

    def test_blocks_management_page_lists_blocked(self):
        UserBlock.objects.create(blocker=self.viewer, blocked=self.poster)
        self._login_viewer()
        resp = self.client.get(reverse("blocks"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.poster.name)
        self.assertContains(resp, reverse("unblock_user", args=[self.poster.id]))


class ReportTests(TestCase):
    def setUp(self):
        self.reporter = make_user("reporter", "Rex Reporter")
        self.subject = make_user("subject", "Sam Subject")

    def _login_reporter(self):
        self.client.login(username="reporter", password="pw-reporter")

    def test_report_form_renders(self):
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        resp = self.client.get(reverse("report_solid", args=[solid.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Why are you reporting this?")
        self.assertContains(resp, "Sketchy ask")  # context_label echoes the ask
        self.assertContains(resp, "Offering money")  # money in either direction
        self.assertNotContains(resp, "---------")  # no auto blank radio option

    def test_impersonation_is_a_report_reason(self):
        self._login_reporter()
        resp = self.client.get(reverse("report_user", args=[self.subject.id]))
        self.assertContains(resp, "Pretending to be someone else")
        self.client.post(
            reverse("report_user", args=[self.subject.id]),
            {"reason": ReportReason.IMPERSONATION, "details": "Uses my friend's name"},
        )
        r = Report.objects.get()
        self.assertEqual(r.reason, ReportReason.IMPERSONATION)
        self.assertEqual(r.reported_user_id, self.subject.id)

    def test_report_user_no_context(self):
        self._login_reporter()
        resp = self.client.post(
            reverse("report_user", args=[self.subject.id]), {"reason": ReportReason.SPAM}
        )
        self.assertEqual(resp.status_code, 200)  # confirmation page (offers a follow-up block)
        r = Report.objects.get()
        self.assertEqual(r.reporter_id, self.reporter.id)
        self.assertEqual(r.reported_user_id, self.subject.id)
        self.assertIsNone(r.solid_id)
        self.assertIsNone(r.bid_id)
        self.assertIsNone(r.message_id)

    def test_report_solid_sets_asker_and_solid(self):
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        self.client.post(
            reverse("report_solid", args=[solid.id]),
            {"reason": ReportReason.PAYMENT_ASK, "details": "asked me to pay"},
        )
        r = Report.objects.get()
        self.assertEqual(r.reported_user_id, self.subject.id)
        self.assertEqual(r.solid_id, solid.id)
        self.assertEqual(r.reason, ReportReason.PAYMENT_ASK)

    def test_report_bid_asker_only(self):
        solid = _remote_solid(self.reporter, "My ask")
        bid = Bid.objects.create(solid=solid, bidder=self.subject, status=BidStatus.PENDING)
        self._login_reporter()  # reporter is the asker → allowed
        self.client.post(reverse("report_bid", args=[bid.id]), {"reason": ReportReason.HARASSMENT})
        r = Report.objects.get()
        self.assertEqual(r.reported_user_id, self.subject.id)
        self.assertEqual(r.bid_id, bid.id)

    def test_report_bid_non_asker_404(self):
        # A third party (not the solid's asker) can't see or report the bid.
        other = make_user("other", "Ozzy Other")
        solid = _remote_solid(other, "Someone's ask")
        bid = Bid.objects.create(solid=solid, bidder=self.subject, status=BidStatus.PENDING)
        self._login_reporter()
        resp = self.client.get(reverse("report_bid", args=[bid.id]))
        self.assertEqual(resp.status_code, 404)

    def test_report_message_participant_only(self):
        solid, bid, convo = _choose(self.reporter, self.subject)
        msg = Message.objects.create(conversation=convo, sender=self.subject, body="rude thing")
        self._login_reporter()  # reporter is a participant (the asker)
        self.client.post(reverse("report_message", args=[msg.id]), {"reason": ReportReason.SAFETY})
        r = Report.objects.get()
        self.assertEqual(r.reported_user_id, self.subject.id)
        self.assertEqual(r.message_id, msg.id)

    def test_report_message_non_participant_404(self):
        solid, bid, convo = _choose(self.reporter, self.subject)
        msg = Message.objects.create(conversation=convo, sender=self.subject, body="rude thing")
        outsider = make_user("outsider", "Odie Outsider")
        self.client.login(username="outsider", password="pw-outsider")
        resp = self.client.get(reverse("report_message", args=[msg.id]))
        self.assertEqual(resp.status_code, 404)

    def test_cannot_report_self(self):
        self._login_reporter()
        resp = self.client.post(
            reverse("report_user", args=[self.reporter.id]), {"reason": ReportReason.SPAM}
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Report.objects.exists())

    def test_duplicate_open_report_is_blocked(self):
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        url = reverse("report_solid", args=[solid.id])
        self.client.post(url, {"reason": ReportReason.SPAM})
        self.client.post(url, {"reason": ReportReason.HARASSMENT})  # second filing blocked
        self.assertEqual(
            Report.objects.filter(reporter=self.reporter, solid=solid).count(), 1
        )

    def test_reported_ask_shows_reported_state(self):
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        self.client.post(reverse("report_solid", args=[solid.id]), {"reason": ReportReason.SPAM})
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertContains(resp, "Reported — under review")
        self.assertNotContains(resp, reverse("report_solid", args=[solid.id]))

    def test_confirmation_offers_block(self):
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        resp = self.client.post(reverse("report_solid", args=[solid.id]), {"reason": ReportReason.SPAM})
        self.assertContains(resp, "Also block")
        self.assertContains(resp, reverse("block_user", args=[self.subject.id]))

    def test_confirmation_skips_block_when_already_blocked(self):
        # Reporting from the blocked-state profile: no point offering a block again. (A
        # blocked user's *solid* is walled/404, so report_user is the reachable path here.)
        UserBlock.objects.create(blocker=self.reporter, blocked=self.subject)
        self._login_reporter()
        resp = self.client.post(reverse("report_user", args=[self.subject.id]), {"reason": ReportReason.SPAM})
        self.assertNotContains(resp, "Also block")

    def test_reported_state_is_private_to_the_reporter(self):
        # A's report must not be visible to another viewer B — B sees the normal link,
        # never "Reported". Whether an ask was reported is a moderation-only signal.
        solid = _remote_solid(self.subject, "Sketchy ask")
        self._login_reporter()
        self.client.post(reverse("report_solid", args=[solid.id]), {"reason": ReportReason.SPAM})

        other = make_user("bystander", "Bea Bystander")
        self.client.login(username="bystander", password="pw-bystander")
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertNotContains(resp, "Reported — under review")
        self.assertContains(resp, reverse("report_solid", args=[solid.id]))  # link still offered

    def test_handled_report_allows_re_report(self):
        # A resolved/dismissed report doesn't block a fresh one if the issue recurs.
        solid = _remote_solid(self.subject, "Sketchy ask")
        Report.objects.create(
            reporter=self.reporter, reported_user=self.subject, solid=solid,
            reason=ReportReason.SPAM, handled_at=timezone.now(),
        )
        self._login_reporter()
        self.client.post(reverse("report_solid", args=[solid.id]), {"reason": ReportReason.SPAM})
        self.assertEqual(
            Report.objects.filter(reporter=self.reporter, solid=solid).count(), 2
        )


class AdminModerationActionTests(TestCase):
    """The moderation admin actions run the same cascades as the user-facing flows."""

    def setUp(self):
        self.mod = make_user("mod", "Mo Mod", is_staff=True, is_superuser=True)
        self.client.login(username="mod", password="pw-mod")
        self.asker = make_user("ada", "Ada Asker")
        self.helper = make_user("hank", "Hank Helper")

    def _run_action(self, changelist, action, pk):
        return self.client.post(
            reverse(changelist),
            {"action": action, "_selected_action": [str(pk)]},
        )

    def test_suspend_user_action_cascades(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._run_action("admin:core_user_changelist", "suspend_users", self.asker.id)

        self.asker.refresh_from_db(); solid.refresh_from_db()
        bid.refresh_from_db(); convo.refresh_from_db()
        self.assertFalse(self.asker.is_active)
        self.assertIsNotNone(self.asker.deactivated_at)
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)  # their in-progress ask closed
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.MODERATOR)  # provenance
        self.assertEqual(bid.status, BidStatus.ASK_WITHDRAWN)  # cascade stays ask_withdrawn
        self.assertIsNotNone(convo.archived_at)

    def test_suspend_marks_users_own_bid_removed_by_admin(self):
        # The suspended user's *own* outstanding bid on someone else's solid is a moderator
        # takedown, not a voluntary withdrawal.
        other = make_user("ozzy", "Ozzy Other")
        their_solid = _remote_solid(other, "Someone else's ask")
        my_bid = Bid.objects.create(solid=their_solid, bidder=self.asker, status=BidStatus.PENDING)
        self._run_action("admin:core_user_changelist", "suspend_users", self.asker.id)
        my_bid.refresh_from_db()
        self.assertEqual(my_bid.status, BidStatus.REMOVED_BY_ADMIN)

    def test_withdraw_solid_action_cascades(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._run_action("admin:core_solid_changelist", "withdraw_solids", solid.id)

        solid.refresh_from_db(); bid.refresh_from_db(); convo.refresh_from_db()
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.MODERATOR)
        self.assertEqual(bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertIsNotNone(convo.archived_at)

    def test_retract_bid_action_releases_chosen(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._run_action("admin:core_bid_changelist", "withdraw_bids", bid.id)

        solid.refresh_from_db(); bid.refresh_from_db(); convo.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.REMOVED_BY_ADMIN)  # admin takedown, not bidder
        self.assertEqual(solid.status, SolidStatus.OPEN)  # chosen bid released → back to open
        self.assertIsNotNone(convo.archived_at)

    def test_reactivate_user_action_re_enables_login(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        self._run_action("admin:core_user_changelist", "suspend_users", self.asker.id)
        self._run_action("admin:core_user_changelist", "reactivate_users", self.asker.id)

        self.asker.refresh_from_db(); solid.refresh_from_db()
        self.assertTrue(self.asker.is_active)
        self.assertIsNone(self.asker.deactivated_at)  # invariant restored
        # The suspension cascade is one-way: the withdrawn ask stays terminal.
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.MODERATOR)

    def test_admin_can_change_a_users_name(self):
        # Admin is the only path to rename a member (it's not editable in-app), so the user
        # change page must offer an editable name field.
        resp = self.client.get(reverse("admin:core_user_change", args=[self.asker.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'name="name"')
        self.assertNotIn("name", resp.context["adminform"].readonly_fields)

    def test_reactivate_skips_active_users(self):
        # A no-op on someone already active must not clobber their live deactivated_at=None.
        self._run_action("admin:core_user_changelist", "reactivate_users", self.asker.id)
        self.asker.refresh_from_db()
        self.assertTrue(self.asker.is_active)
        self.assertIsNone(self.asker.deactivated_at)


class ReportPageActionTests(TestCase):
    """Object-level moderation buttons on the Report change page."""

    def setUp(self):
        self.mod = make_user("mod", "Mo Mod", is_staff=True, is_superuser=True)
        self.client.login(username="mod", password="pw-mod")
        self.asker = make_user("ada", "Ada Asker")
        self.helper = make_user("hank", "Hank Helper")

    def _report(self, **fields):
        return Report.objects.create(
            reporter=self.helper, reported_user=self.asker, reason=ReportReason.SPAM, **fields
        )

    def test_change_page_renders_action_buttons(self):
        solid = _remote_solid(self.asker, "Sketchy ask")
        report = self._report(solid=solid)
        resp = self.client.get(reverse("admin:core_report_change", args=[report.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Moderation actions")
        self.assertContains(resp, "Withdraw this ask")
        self.assertContains(resp, "Suspend this user")
        self.assertContains(resp, "Mark handled")

    def test_change_page_notes_when_ask_already_withdrawn(self):
        # The withdraw button hides, but a note explains why (not a silent omission).
        solid = _remote_solid(self.asker, "Gone ask")
        solid.status = SolidStatus.WITHDRAWN
        solid.withdrawn_reason = WithdrawnReason.MODERATOR
        solid.save()
        report = self._report(solid=solid)
        resp = self.client.get(reverse("admin:core_report_change", args=[report.pk]))
        self.assertContains(resp, "already withdrawn")
        self.assertNotContains(resp, "Withdraw this ask")

    def test_withdraw_ask_button(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        report = self._report(solid=solid)
        resp = self.client.post(reverse("admin:core_report_withdraw_solid", args=[report.pk]))
        self.assertEqual(resp.status_code, 302)  # back to the report page
        solid.refresh_from_db(); bid.refresh_from_db(); convo.refresh_from_db()
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.MODERATOR)
        self.assertEqual(bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertIsNotNone(convo.archived_at)

    def test_retract_bid_button(self):
        solid, bid, convo = _choose(self.asker, self.helper)
        # A bid reported by the asker; retracting a chosen bid reopens the solid.
        report = Report.objects.create(
            reporter=self.asker, reported_user=self.helper, bid=bid, reason=ReportReason.SPAM
        )
        self.client.post(reverse("admin:core_report_retract_bid", args=[report.pk]))
        solid.refresh_from_db(); bid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.REMOVED_BY_ADMIN)
        self.assertEqual(solid.status, SolidStatus.OPEN)

    def test_suspend_user_button(self):
        solid = _remote_solid(self.asker, "Their open ask")
        report = self._report(solid=solid)
        self.client.post(reverse("admin:core_report_suspend_user", args=[report.pk]))
        self.asker.refresh_from_db(); solid.refresh_from_db()
        self.assertFalse(self.asker.is_active)
        self.assertEqual(solid.status, SolidStatus.WITHDRAWN)
        self.assertEqual(solid.withdrawn_reason, WithdrawnReason.MODERATOR)

    def test_suspended_user_report_shows_reactivate_not_suspend(self):
        from core.views import deactivate_user

        deactivate_user(self.asker, timezone.now(), by_admin=True)
        report = self._report()
        resp = self.client.get(reverse("admin:core_report_change", args=[report.pk]))
        self.assertContains(resp, "Reactivate this user")
        self.assertNotContains(resp, "Suspend this user")

    def test_reactivate_user_button(self):
        from core.views import deactivate_user

        deactivate_user(self.asker, timezone.now(), by_admin=True)
        report = self._report()
        resp = self.client.post(reverse("admin:core_report_reactivate_user", args=[report.pk]))
        self.assertEqual(resp.status_code, 302)  # back to the report page
        self.asker.refresh_from_db()
        self.assertTrue(self.asker.is_active)
        self.assertIsNone(self.asker.deactivated_at)

    def test_mark_handled_button(self):
        report = self._report()
        self.client.post(reverse("admin:core_report_mark_handled", args=[report.pk]))
        report.refresh_from_db()
        self.assertIsNotNone(report.handled_at)
        self.assertEqual(report.handled_by_id, self.mod.id)

    def test_action_requires_post(self):
        # A GET on an action URL must not mutate — just bounce back to the report page.
        solid = _remote_solid(self.asker, "Their open ask")
        report = self._report(solid=solid)
        self.client.get(reverse("admin:core_report_withdraw_solid", args=[report.pk]))
        solid.refresh_from_db()
        self.assertEqual(solid.status, SolidStatus.OPEN)  # unchanged


class ModerationVisibilityTests(TestCase):
    """Moderation provenance is owner-visible only (the chosen policy)."""

    def setUp(self):
        self.asker = make_user("ada", "Ada Asker")
        self.helper = make_user("hank", "Hank Helper")
        self.viewer = make_user("vic", "Val Viewer")

    def _login(self, who):
        self.client.login(username=who.username, password="pw-" + who.username)

    def _remove_ask(self, description):
        solid = _remote_solid(self.asker, description)
        solid.status = SolidStatus.WITHDRAWN
        solid.withdrawn_reason = WithdrawnReason.MODERATOR
        solid.save()
        return solid

    def test_admin_removed_ask_hides_description_from_everyone(self):
        solid = self._remove_ask("SUPER SECRET ASK TEXT")
        for who in (self.asker, self.viewer):
            self._login(who)
            resp = self.client.get(reverse("solid_detail", args=[solid.id]))
            self.assertNotContains(resp, "SUPER SECRET ASK TEXT")  # original never shown
            self.assertContains(resp, "This ask was removed")      # neutral stub

    def test_admin_removed_ask_provenance_is_owner_only(self):
        solid = self._remove_ask("some ask")
        self._login(self.asker)
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertContains(resp, "removed by a moderator")  # owner sees provenance
        self._login(self.viewer)
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertNotContains(resp, "removed by a moderator")  # others: generic
        self.assertContains(resp, "This solid was withdrawn")

    def test_admin_removed_bid_hidden_from_asker(self):
        solid = _remote_solid(self.asker, "Open ask")
        Bid.objects.create(
            solid=solid, bidder=self.helper, note="ABUSIVE NOTE TEXT",
            status=BidStatus.REMOVED_BY_ADMIN,
        )
        self._login(self.asker)
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertNotContains(resp, "ABUSIVE NOTE TEXT")  # reportable note gone
        self.assertNotContains(resp, "Hank Helper")  # bid row dropped entirely

    def test_admin_removed_bid_is_a_stub_for_the_bidder(self):
        solid = _remote_solid(self.asker, "Open ask")
        Bid.objects.create(
            solid=solid, bidder=self.helper, note="ABUSIVE NOTE TEXT",
            status=BidStatus.REMOVED_BY_ADMIN,
        )
        self._login(self.helper)
        resp = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertContains(resp, "Removed by a moderator")  # status stub on their own bid
        self.assertNotContains(resp, "ABUSIVE NOTE TEXT")  # own note suppressed too
