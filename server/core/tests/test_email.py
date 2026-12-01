import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import emails
from core.models import Session, User
from .factories import make_user

ORIGIN = "https://solid.example"


def _link(message):
    return re.search(rf"{re.escape(ORIGIN)}(/\S+)", message.body).group(1)


@override_settings(SITE_ORIGIN=ORIGIN)
class AddAndVerifyEmailTests(TestCase):
    def setUp(self):
        self.user = make_user("myself", "Mel Member")
        self.client.login(username="myself", password="pw-myself")

    def add(self, email, password="pw-myself", client=None):
        return (client or self.client).post(
            reverse("add_email"), {"email": email, "password": password}, follow=True
        )

    def test_add_requires_the_current_password(self):
        resp = self.add("mel@example.com", password="wrong")
        self.assertContains(resp, "That password is incorrect.")
        self.assertEqual(len(mail.outbox), 0)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.pending_email)

    def test_add_sends_a_link_and_holds_the_address_as_pending(self):
        resp = self.add("Mel@Example.com")
        self.assertContains(resp, "Check mel@example.com for a link")
        self.user.refresh_from_db()
        self.assertEqual(self.user.pending_email, "mel@example.com")
        self.assertIsNone(self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["mel@example.com"])
        self.assertIn(ORIGIN + "/email/verify/", mail.outbox[0].body)

    def test_following_the_link_verifies_and_is_single_use(self):
        self.add("mel@example.com")
        link = _link(mail.outbox[0])
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "Email confirmed: mel@example.com.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "mel@example.com")
        self.assertIsNotNone(self.user.email_verified_at)
        self.assertIsNone(self.user.pending_email)
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "no longer valid")

    def test_link_works_without_being_signed_in(self):
        self.add("mel@example.com")
        self.client.logout()
        resp = self.client.get(_link(mail.outbox[0]))
        self.assertRedirects(resp, reverse("login"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "mel@example.com")

    def test_a_newer_request_kills_older_links(self):
        self.add("first@example.com")
        old_link = _link(mail.outbox[0])
        User.objects.filter(pk=self.user.pk).update(pending_email_sent_at=None)  # skip cooldown
        self.add("second@example.com")
        self.client.get(old_link)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email)
        self.client.get(_link(mail.outbox[1]))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "second@example.com")

    def test_expired_or_forged_links_are_rejected(self):
        self.add("mel@example.com")
        link = _link(mail.outbox[0])
        with patch.object(emails, "EMAIL_VERIFY_MAX_AGE", timedelta(seconds=-1)):
            resp = self.client.get(link, follow=True)
        self.assertContains(resp, "invalid or has expired")
        resp = self.client.get(link[:-3] + "xyz/", follow=True)
        self.assertContains(resp, "invalid or has expired")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email)

    def test_change_keeps_the_old_address_until_confirmed_then_notifies_it(self):
        User.objects.filter(pk=self.user.pk).update(email="old@example.com", email_verified_at=timezone.now())
        self.add("new@example.com")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "old@example.com")
        self.client.get(_link(mail.outbox[0]))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@example.com")
        notice = mail.outbox[1]
        self.assertEqual(notice.to, ["old@example.com"])
        self.assertIn("new@example.com", notice.body)

    def test_cannot_re_add_your_own_verified_address(self):
        User.objects.filter(pk=self.user.pk).update(email="mel@example.com", email_verified_at=timezone.now())
        resp = self.add("MEL@example.com")
        self.assertContains(resp, "already your email address")

    def test_an_address_verified_elsewhere_looks_the_same_but_sends_nothing(self):
        make_user("other", "Otto Other", email="taken@example.com")
        resp = self.add("taken@example.com")
        self.assertContains(resp, "Check taken@example.com for a link")
        self.assertEqual(len(mail.outbox), 0)

    def test_pending_claims_block_no_one_and_the_loser_is_dropped(self):
        other = make_user("other", "Otto Other")
        other_client = self.client_class()
        other_client.login(username="other", password="pw-other")
        self.add("shared@example.com")
        self.add("shared@example.com", password="pw-other", client=other_client)
        mine, theirs = _link(mail.outbox[0]), _link(mail.outbox[1])
        other_client.get(theirs)
        other.refresh_from_db()
        self.assertEqual(other.email, "shared@example.com")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.pending_email)  # dropped when the other confirmed
        resp = self.client.get(mine, follow=True)
        self.assertContains(resp, "no longer valid")

    def test_cooldown_limits_sends(self):
        self.add("mel@example.com")
        resp = self.client.post(reverse("resend_verification"), follow=True)
        self.assertContains(resp, "wait a couple of minutes")
        resp = self.add("another@example.com")
        self.assertContains(resp, "wait a couple of minutes")
        self.assertEqual(len(mail.outbox), 1)
        User.objects.filter(pk=self.user.pk).update(
            pending_email_sent_at=timezone.now() - emails.EMAIL_VERIFY_RESEND_COOLDOWN
        )
        resp = self.client.post(reverse("resend_verification"), follow=True)
        self.assertContains(resp, "We sent a new link to mel@example.com.")
        self.assertEqual(len(mail.outbox), 2)

    def test_a_failed_send_is_reported_not_a_500(self):
        with patch("core.emails.EmailMessage.send", side_effect=OSError("down")), self.assertLogs(
            "core.emails", "ERROR"
        ):
            resp = self.add("mel@example.com")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "couldn&#x27;t send the email")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.pending_email)
        self.assertIsNone(self.user.pending_email_sent_at)

    def test_account_page_shows_email_state(self):
        resp = self.client.get(reverse("account"))
        self.assertContains(resp, "Add an email so you can reset your password")
        self.add("mel@example.com")
        resp = self.client.get(reverse("account"))
        self.assertContains(resp, "Waiting for confirmation: <b>mel@example.com</b>")


@override_settings(SITE_ORIGIN=ORIGIN)
class PasswordResetTests(TestCase):
    GENERIC = "If that matches an account with a confirmed email address"

    def setUp(self):
        self.user = make_user("myself", "Mel Member", email="mel@example.com")

    def request_reset(self, identifier):
        return self.client.post(reverse("password_reset"), {"identifier": identifier}, follow=True)

    def test_by_username_sends_the_username_and_a_link(self):
        resp = self.request_reset("myself")
        self.assertContains(resp, self.GENERIC)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["mel@example.com"])
        self.assertIn("myself", mail.outbox[0].body)
        self.assertIn(ORIGIN + "/password-reset/", mail.outbox[0].body)

    def test_by_email_is_case_insensitive(self):
        self.request_reset("MEL@Example.com")
        self.assertEqual(len(mail.outbox), 1)

    def test_no_enumeration(self):
        make_user("noemail", "Nora None")
        inactive = make_user("gone", "Gus Gone", email="gone@example.com")
        User.objects.filter(pk=inactive.pk).update(is_active=False, deactivated_at=timezone.now())
        for ident in ("nobody", "nobody@example.com", "noemail", "gone"):
            resp = self.request_reset(ident)
            self.assertContains(resp, self.GENERIC)
        self.assertEqual(len(mail.outbox), 0)

    def test_pending_address_is_not_used_for_reset(self):
        make_user("pend", "Pat Pending")
        User.objects.filter(username="pend").update(pending_email="pat@example.com")
        self.request_reset("pat@example.com")
        self.request_reset("pend")
        self.assertEqual(len(mail.outbox), 0)

    def test_cooldown_sends_once_with_the_same_answer(self):
        self.request_reset("myself")
        resp = self.request_reset("myself")
        self.assertContains(resp, self.GENERIC)
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_send_gives_the_same_answer_and_no_cooldown(self):
        with patch("core.emails.EmailMessage.send", side_effect=OSError("down")), self.assertLogs(
            "core.emails", "ERROR"
        ):
            resp = self.request_reset("myself")
        self.assertContains(resp, self.GENERIC)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.password_reset_sent_at)

    def test_reset_link_sets_password_signs_out_everywhere_and_is_single_use(self):
        device = self.client_class()
        device.login(username="myself", password="pw-myself")
        self.assertTrue(Session.objects.filter(user=self.user).exists())
        self.request_reset("myself")
        link = _link(mail.outbox[0])
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "Choose a new password")
        form_url = resp.redirect_chain[-1][0]
        resp = self.client.post(
            form_url,
            {"new_password1": "brand-New-pass-42", "new_password2": "brand-New-pass-42"},
            follow=True,
        )
        self.assertContains(resp, "Your password has been reset.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("brand-New-pass-42"))
        self.assertFalse(Session.objects.filter(user=self.user).exists())
        resp = self.client.get(link, follow=True)
        self.assertContains(resp, "This link doesn't work anymore")

    def test_mismatched_passwords_are_rejected(self):
        self.request_reset("myself")
        resp = self.client.get(_link(mail.outbox[0]), follow=True)
        resp = self.client.post(
            resp.redirect_chain[-1][0],
            {"new_password1": "brand-New-pass-42", "new_password2": "other-New-pass-42"},
        )
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("pw-myself"))

    def test_deactivated_account_cannot_use_an_earlier_link(self):
        self.request_reset("myself")
        User.objects.filter(pk=self.user.pk).update(is_active=False, deactivated_at=timezone.now())
        resp = self.client.get(_link(mail.outbox[0]), follow=True)
        self.assertContains(resp, "This link doesn't work anymore")

    def test_login_page_links_to_reset(self):
        self.assertContains(self.client.get(reverse("login")), reverse("password_reset"))


class EmailNormalizationTests(TestCase):
    def test_saved_addresses_are_lowercased_and_count_as_verified(self):
        user = make_user("myself", "Mel Member")
        user.email = " Mel@Example.COM "
        user.pending_email = "New@Example.com"
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.email, "mel@example.com")
        self.assertIsNotNone(user.email_verified_at)
        self.assertEqual(user.pending_email, "new@example.com")
