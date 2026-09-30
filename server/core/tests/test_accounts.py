from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.models import User
from .factories import make_user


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


class SignupTests(TestCase):
    ADDRESS = "365, 5th Avenue, Midtown South, Manhattan, New York, USA"

    def _post(self, **overrides):
        data = {
            "name": "New User",
            "email": "new@example.com",
            "password": "brave-otter-92",
            "date_of_birth": "1990-05-01",
            "home_lat": "40.74851885",
            "home_lon": "-73.98363927",
            "home_granularity": "neighborhood",
            "home_display_name": self.ADDRESS,
            "home_label": "Midtown South, Manhattan",
            "linkedin_url": "https://linkedin.com/in/new",
            "agree_18": "on",
            "agree_no_money": "on",
        }
        data.update(overrides)
        return self.client.post(reverse("signup"), data)

    def test_signup_saves_home_pick_and_linkedin(self):
        self._post()
        user = User.objects.get(email="new@example.com")
        self.assertIsNotNone(user.home_point)
        self.assertEqual(user.home_place_name, self.ADDRESS)  # private full pick
        self.assertEqual(user.home_label, "Midtown South, Manhattan")  # public coarse
        self.assertEqual(user.linkedin_url, "https://linkedin.com/in/new")
        self.assertEqual(user.birth_year, 1990)

    def test_signup_without_home(self):
        self._post(
            email="nohome@example.com",
            home_lat="", home_lon="", home_granularity="",
            home_display_name="", home_label="",
        )
        user = User.objects.get(email="nohome@example.com")
        self.assertIsNone(user.home_point)
        self.assertIsNone(user.home_label)

    def test_signup_shows_home_picker_and_visibility_notice(self):
        resp = self.client.get(reverse("signup"))
        self.assertContains(resp, "data-place-picker")  # picker present
        self.assertContains(resp, "Shown to all signed-in members")  # LinkedIn notice

    def test_missing_email_renders_inline_error(self):
        # The form is novalidate (native validation collides with Firefox autofill),
        # so a blank required field must surface as a server-rendered inline error.
        before = User.objects.count()
        resp = self._post(email="")
        self.assertEqual(resp.status_code, 200)  # re-rendered, not redirected
        self.assertContains(resp, "This field is required.")
        self.assertEqual(User.objects.count(), before)  # nothing created


    def test_email_race_is_a_form_error_not_a_500(self):
        # Simulate losing the race: the account appears after clean_email's check ran.
        make_user("new@example.com", "Early Bird")
        with patch("core.forms.SignupForm.clean_email", lambda form: "new@example.com"):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)  # re-rendered with the error
        self.assertContains(resp, "An account with this email already exists.")
        self.assertEqual(User.objects.filter(email="new@example.com").count(), 1)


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
