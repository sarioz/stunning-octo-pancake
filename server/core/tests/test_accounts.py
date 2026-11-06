import html
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from core.models import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, User
from .factories import make_user


class UserInitialsTests(TestCase):
    def test_initials(self):
        cases = {"Jordan Rivera": "JR", "Mara": "M", "ada b c lovelace": "AL"}
        for i, (name, expected) in enumerate(cases.items()):
            self.assertEqual(make_user(f"user{i}", name).initials, expected)


class AvatarRenderTests(TestCase):
    def test_topbar_avatar_shows_initials(self):
        make_user("jordan", "Jordan Rivera")
        self.client.login(username="jordan", password="pw-jordan")
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'class="avatar"')
        self.assertContains(resp, ">JR<")


class SignupTests(TestCase):
    ADDRESS = "365, 5th Avenue, Midtown South, Manhattan, New York, USA"

    def _post(self, **overrides):
        data = {
            "name": "New User",
            "username": "newuser",
            "password": "brave-otter-92",
            "password2": "brave-otter-92",
            "date_of_birth": "1990-05-01",
            "home_lat": "40.74851885",
            "home_lon": "-73.98363927",
            "home_granularity": "neighborhood",
            "home_display_name": self.ADDRESS,
            "home_label": "Midtown South, Manhattan",
            "agree_18": "on",
            "agree_no_money": "on",
        }
        data.update(overrides)
        return self.client.post(reverse("signup"), data)

    def test_signup_saves_home_pick(self):
        resp = self._post()
        self.assertRedirects(resp, reverse("welcome"))  # the tetrahedron moment
        user = User.objects.get(username="newuser")
        self.assertIsNone(user.email)  # email is not collected at signup
        self.assertIsNotNone(user.home_point)
        self.assertEqual(user.home_place_name, self.ADDRESS)  # private full pick
        self.assertEqual(user.home_label, "Midtown South, Manhattan")  # public coarse
        self.assertEqual(user.birth_year, 1990)

    def test_signup_encourages_real_name_and_warns_it_is_permanent(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, "use your real name")
        self.assertContains(resp, "be able to change it later.")
        self.assertNotContains(resp, "contacting an admin")  # don't invite admin requests

    def test_password_rules_shown_up_front(self):
        # Before any submission, the page lists every configured password rule.
        from django.contrib.auth.password_validation import password_validators_help_texts

        resp = self.client.get(reverse("signup"))
        rules = password_validators_help_texts()
        self.assertTrue(rules)
        for rule in rules:
            self.assertContains(resp, html.escape(rule))

    def test_password_too_similar_to_name_or_username_rejected(self):
        # The "personal information" rule must actually compare against what was entered.
        for field, pw in (("username", "riverajordan1"), ("name", "jordanrivera")):
            with self.subTest(field=field):
                resp = self._post(
                    name="Jordan Rivera", username="riverajordan1", password=pw, password2=pw
                )
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "too similar")
        self.assertFalse(User.objects.exists())

    def test_agreements_marked_required_up_front(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, "Required to join:")
        self.assertContains(resp, "I confirm I am 18 or older.</label>")  # no "(required)", no colon
        self.assertContains(resp, "I understand no money changes hands on Solid.</label>")

    def test_missing_agreements_say_which_and_block_signup(self):
        resp = self._post(agree_18="", agree_no_money="")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "You must confirm you&#x27;re 18 or older to sign up.")
        self.assertContains(resp, "You must agree that no money changes hands to sign up.")
        self.assertFalse(User.objects.exists())

    def test_password_must_be_confirmed(self):
        resp = self._post(password2="brave-otter-93")  # one-character typo
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "The passwords don&#x27;t match.")
        self.assertFalse(User.objects.exists())
        resp = self._post(password2="")
        self.assertContains(resp, "This field is required.")
        self.assertFalse(User.objects.exists())

    def test_password_fields_offer_show_toggle(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, 'name="password2"')
        self.assertContains(resp, "Confirm password")
        self.assertEqual(resp.content.decode().count("data-reveal"), 2)  # both fields
        self.assertContains(resp, "reveal_password.js")

    def test_signup_form_has_no_email_field(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, 'name="username"')
        self.assertNotContains(resp, 'name="email"')

    def test_signup_without_home(self):
        self._post(
            username="nohome",
            home_lat="", home_lon="", home_granularity="",
            home_display_name="", home_label="",
        )
        user = User.objects.get(username="nohome")
        self.assertIsNone(user.home_point)
        self.assertIsNone(user.home_label)

    def test_signup_shows_home_picker_and_no_linkedin(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, "data-place-picker")  # picker present
        self.assertNotContains(resp, "LinkedIn")  # dropped: unverifiable, impersonation risk

    def test_missing_username_renders_inline_error(self):
        # The form is novalidate (native validation collides with Firefox autofill),
        # so a blank required field must surface as a server-rendered inline error.
        before = User.objects.count()
        resp = self._post(username="")
        self.assertEqual(resp.status_code, 200)  # re-rendered, not redirected
        self.assertContains(resp, "This field is required.")
        self.assertEqual(User.objects.count(), before)  # nothing created

    def test_username_must_be_lowercase_alphanumeric(self):
        for bad in ("NewUser", "new@user", "new_user", "new user", "new.user", "nëw"):
            with self.subTest(username=bad):
                resp = self._post(username=bad)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "Use only lowercase letters")
        self.assertFalse(User.objects.exists())

    def test_username_length_bounds(self):
        short = "a" * (USERNAME_MIN_LENGTH - 1)
        long = "a" * (USERNAME_MAX_LENGTH + 1)
        self.assertContains(self._post(username=short), f"at least {USERNAME_MIN_LENGTH}")
        self.assertEqual(self._post(username=long).status_code, 200)  # rejected, re-rendered
        self.assertFalse(User.objects.exists())
        self._post(username="a" * USERNAME_MIN_LENGTH)
        self.assertTrue(User.objects.filter(username="a" * USERNAME_MIN_LENGTH).exists())

    def test_taken_username_rejected(self):
        make_user("newuser", "Early Bird")
        resp = self._post()
        self.assertContains(resp, "That username is taken.")
        self.assertEqual(User.objects.filter(username="newuser").count(), 1)

    def test_username_race_is_a_form_error_not_a_500(self):
        # Simulate losing the race: the account appears after clean_username's check ran.
        make_user("newuser", "Early Bird")
        with patch("core.forms.SignupForm.clean_username", lambda form: "newuser"):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)  # re-rendered with the error
        self.assertContains(resp, "That username is taken.")
        self.assertEqual(User.objects.filter(username="newuser").count(), 1)


class UsernameInvariantTests(TestCase):
    def test_db_rejects_invalid_username(self):
        # The CHECK constraint is the backstop behind the form's validation.
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=make_user("valid1", "Val").pk).update(username="Bad@One")

    def test_sign_in_ignores_case(self):
        make_user("jordan", "Jordan Rivera")
        resp = self.client.post(reverse("login"), {"username": "Jordan", "password": "pw-jordan"})
        self.assertRedirects(resp, reverse("feed"))

    def test_email_is_optional_and_unique_when_present(self):
        make_user("nomail1", "No Mail")
        make_user("nomail2", "No Mail Either")  # two NULL emails coexist
        make_user("withmail", "Has Mail", email="Same@Example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user("dupmail", "Dup", email="same@example.com")  # case-insensitive clash


class AccountMenuTests(TestCase):
    def setUp(self):
        make_user("mia", "Mia Me")
        self.assertTrue(self.client.login(username="mia", password="pw-mia"))

    def test_menu_shows_identity_and_logout(self):
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'id="user-menu"')
        self.assertContains(resp, '<div class="menu-username muted small">mia</div>')
        self.assertContains(resp, reverse("logout"))

    def test_logout_from_menu_still_works(self):
        self.client.post(reverse("logout"))
        resp = self.client.get(reverse("feed"))
        self.assertEqual(resp.status_code, 302)  # logged out → login redirect
