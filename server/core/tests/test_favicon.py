from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from core.models import Notification, NotificationType
from .factories import make_user


class FaviconTests(TestCase):
    def setUp(self):
        self.user = make_user("jordan", "Jordan Rivera")
        self.client.login(username="jordan", password="pw-jordan")

    def test_assets_exist(self):
        for name in ("favicon.svg", "favicon-unread.svg", "favicon-32.png", "apple-touch-icon.png"):
            self.assertIsNotNone(finders.find(name), name)

    def test_pages_link_the_tetrahedron(self):
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'id="favicon"')
        self.assertContains(resp, 'href="/static/favicon.svg"')
        self.assertContains(resp, "apple-touch-icon.png")

    def test_unread_notifications_show_the_dot_variant(self):
        other = make_user("other", "Ozzy Other")
        Notification.objects.create(recipient=self.user, actor=other, type=NotificationType.BID_PLACED)
        resp = self.client.get(reverse("feed"))
        self.assertContains(resp, 'href="/static/favicon-unread.svg"')

    def test_root_favicon_ico_redirects(self):
        resp = self.client.get("/favicon.ico")
        self.assertEqual(resp.status_code, 301)
        self.assertTrue(resp["Location"].endswith("favicon-32.png"))
