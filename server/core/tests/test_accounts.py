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
