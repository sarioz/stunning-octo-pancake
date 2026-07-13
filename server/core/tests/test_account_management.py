from django.test import TestCase
from django.urls import reverse

from core.models import (
    Bid,
    BidStatus,
    Conversation,
    Solid,
    SolidStatus,
)
from .factories import make_user


def _pw(user):
    return "pw-" + user.email


class ChangePasswordTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")

    def login(self):
        self.assertTrue(self.client.login(email=self.user.email, password=_pw(self.user)))

    def test_change_password_updates_and_keeps_session(self):
        self.login()
        resp = self.client.post(
            reverse("change_password"),
            {
                "old_password": _pw(self.user),
                "new_password1": "fresh-Passw0rd!",
                "new_password2": "fresh-Passw0rd!",
            },
        )
        self.assertRedirects(resp, reverse("account"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("fresh-Passw0rd!"))
        # update_session_auth_hash keeps the current session alive.
        self.assertEqual(self.client.get(reverse("feed")).status_code, 200)

    def test_wrong_old_password_rejected(self):
        self.login()
        resp = self.client.post(
            reverse("change_password"),
            {
                "old_password": "not-my-password",
                "new_password1": "fresh-Passw0rd!",
                "new_password2": "fresh-Passw0rd!",
            },
        )
        self.assertEqual(resp.status_code, 200)  # re-rendered with errors
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(_pw(self.user)))  # unchanged

    def test_new_password_must_pass_validators(self):
        self.login()
        resp = self.client.post(
            reverse("change_password"),
            {"old_password": _pw(self.user), "new_password1": "123", "new_password2": "123"},
        )
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(_pw(self.user)))

    def test_requires_login(self):
        resp = self.client.get(reverse("change_password"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp.url)


class DeactivateAccountTests(TestCase):
    def setUp(self):
        self.user = make_user("me@example.com", "Mel Member")
        self.other = make_user("viewer@example.com", "Val Viewer")

    def login_me(self):
        self.assertTrue(self.client.login(email=self.user.email, password=_pw(self.user)))

    def _deactivate(self, **overrides):
        data = {"password": _pw(self.user), "understand": "on"}
        data.update(overrides)
        return self.client.post(reverse("deactivate_account"), data)

    def test_deactivate_soft_deletes_and_logs_out(self):
        self.login_me()
        resp = self._deactivate()
        self.assertRedirects(resp, reverse("landing"))
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertIsNotNone(self.user.deactivated_at)
        # Session flushed → a login-required page bounces to login.
        self.assertIn(reverse("login"), self.client.get(reverse("feed")).url)
        # Terminal: cannot sign back in.
        self.assertFalse(self.client.login(email=self.user.email, password=_pw(self.user)))

    def test_deactivated_profile_404s(self):
        self.login_me()
        self._deactivate()
        self.assertTrue(self.client.login(email=self.other.email, password=_pw(self.other)))
        resp = self.client.get(reverse("profile", args=[self.user.id]))
        self.assertEqual(resp.status_code, 404)

    def test_wrong_password_rejected(self):
        self.login_me()
        resp = self._deactivate(password="nope")
        self.assertEqual(resp.status_code, 200)  # re-rendered with errors
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_missing_acknowledgement_rejected(self):
        self.login_me()
        resp = self.client.post(reverse("deactivate_account"), {"password": _pw(self.user)})
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_requires_login(self):
        resp = self.client.get(reverse("deactivate_account"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp.url)


class DeactivateCascadeTests(TestCase):
    """Deactivation closes everything still live and leaves resolved history intact."""

    def setUp(self):
        self.u = make_user("u@example.com", "Uma User")      # the one deactivating
        self.helper = make_user("h@example.com", "Hal Helper")  # bids on u's asks
        self.asker = make_user("a@example.com", "Ada Asker")    # receives u's bids

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password=_pw(user)))

    def _solid(self, asker, description):
        return Solid.objects.create(
            asker=asker, description=description,
            location_mode="required", location_label="Midtown",
        )

    def _choose(self, asker, bid):
        self.login(asker)
        self.client.post(reverse("choose_bid", args=[bid.id]))

    def _resolve(self, asker, solid, hours="2"):
        self.login(asker)
        self.client.post(reverse("resolve_solid", args=[solid.id]), {"actual_hours": hours})

    def test_cascade(self):
        # --- u's own asks ---
        open_ask = self._solid(self.u, "Open ask")
        open_bid = Bid.objects.create(solid=open_ask, bidder=self.helper)

        inprog_ask = self._solid(self.u, "In-progress ask")
        inprog_bid = Bid.objects.create(solid=inprog_ask, bidder=self.helper)
        self._choose(self.u, inprog_bid)
        convo_b = Conversation.objects.get(bid=inprog_bid)

        resolved_ask = self._solid(self.u, "Resolved ask")
        resolved_bid = Bid.objects.create(solid=resolved_ask, bidder=self.helper)
        self._choose(self.u, resolved_bid)
        self._resolve(self.u, resolved_ask)

        # --- u's bids on others' asks ---
        d_open = self._solid(self.asker, "Someone else's open ask")
        u_pending = Bid.objects.create(solid=d_open, bidder=self.u)

        e_inprog = self._solid(self.asker, "Ask where u was chosen")
        u_chosen = Bid.objects.create(solid=e_inprog, bidder=self.u)
        self._choose(self.asker, u_chosen)
        convo_e = Conversation.objects.get(bid=u_chosen)

        f_resolved = self._solid(self.asker, "Ask u fulfilled")
        u_fulfilled = Bid.objects.create(solid=f_resolved, bidder=self.u)
        self._choose(self.asker, u_fulfilled)
        self._resolve(self.asker, f_resolved)

        # --- deactivate u ---
        self.login(self.u)
        resp = self.client.post(
            reverse("deactivate_account"), {"password": _pw(self.u), "understand": "on"}
        )
        self.assertRedirects(resp, reverse("landing"))

        for obj in (open_ask, inprog_ask, resolved_ask, d_open, e_inprog, f_resolved,
                    open_bid, inprog_bid, resolved_bid, u_pending, u_chosen, u_fulfilled,
                    convo_b, convo_e):
            obj.refresh_from_db()

        # u's live asks are withdrawn; their bids close as ask_withdrawn.
        self.assertEqual(open_ask.status, SolidStatus.WITHDRAWN)
        self.assertEqual(open_bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertEqual(inprog_ask.status, SolidStatus.WITHDRAWN)
        self.assertEqual(inprog_bid.status, BidStatus.ASK_WITHDRAWN)
        self.assertIsNotNone(convo_b.archived_at)

        # u's resolved ask + its fulfilled bid are untouched.
        self.assertEqual(resolved_ask.status, SolidStatus.RESOLVED)
        self.assertEqual(resolved_bid.status, BidStatus.FULFILLED)

        # u's live bids are retracted; the chosen one's solid falls back to open.
        self.assertEqual(u_pending.status, BidStatus.WITHDRAWN_BY_BIDDER)
        self.assertEqual(d_open.status, SolidStatus.OPEN)
        self.assertEqual(u_chosen.status, BidStatus.WITHDRAWN_BY_BIDDER)
        self.assertEqual(e_inprog.status, SolidStatus.OPEN)
        self.assertIsNotNone(convo_e.archived_at)

        # u's fulfilled bid (help already given) stays intact.
        self.assertEqual(u_fulfilled.status, BidStatus.FULFILLED)
        self.assertEqual(f_resolved.status, SolidStatus.RESOLVED)


class DeactivatedCounterpartyTests(TestCase):
    """A deactivated user's contribution stays in the other party's history and view."""

    def setUp(self):
        self.u = make_user("u@example.com", "Uma User")     # asker, will deactivate
        self.v = make_user("v@example.com", "Vic Volunteer")  # helper who fulfilled

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password=_pw(user)))

    def test_history_and_view_preserved_after_asker_deactivates(self):
        solid = Solid.objects.create(
            asker=self.u, description="Help u once",
            location_mode="required", location_label="Midtown",
        )
        bid = Bid.objects.create(solid=solid, bidder=self.v)
        self.login(self.u)
        self.client.post(reverse("choose_bid", args=[bid.id]))
        self.client.post(reverse("resolve_solid", args=[solid.id]), {"actual_hours": "3"})
        # u deactivates.
        self.client.post(
            reverse("deactivate_account"), {"password": _pw(self.u), "understand": "on"}
        )
        bid.refresh_from_db()
        self.assertEqual(bid.status, BidStatus.FULFILLED)  # untouched

        # v's completed history still reflects the help.
        self.login(self.v)
        profile = self.client.get(reverse("profile", args=[self.v.id]))
        self.assertContains(profile, "1")  # completed count
        self.assertContains(profile, "3")  # hours

        # v still sees the ask on their My solids.
        self.assertContains(self.client.get(reverse("my_solids")), "Help u once")

        # The resolved solid's detail shows u un-linked with a deactivated marker.
        detail = self.client.get(reverse("solid_detail", args=[solid.id]))
        self.assertContains(detail, "(deactivated)")
        self.assertNotContains(detail, reverse("profile", args=[self.u.id]))
