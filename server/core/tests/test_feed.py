import html
import re
from unittest.mock import patch

from django.contrib.gis.geos import Point
from django.test import TestCase
from django.urls import reverse

from core.models import Bid, BidStatus, LocationMode, Solid, SolidStatus
from .factories import make_user


def _show_more(resp):
    """The 'Show more' query string from a feed response, or None."""
    m = re.search(r'href="(\?[^"]*cursor=[^"]*)"', resp.content.decode())
    return html.unescape(m.group(1)) if m else None

# Home base near Times Square; near/far picked so radius=5 splits them.
HOME = Point(-73.985, 40.758, srid=4326)  # (lon, lat)
NEAR = Point(-73.980, 40.750, srid=4326)  # ~0.6 mi from HOME
FAR = Point(-73.985, 40.550, srid=4326)   # ~14 mi from HOME


class FeedProximityTests(TestCase):
    def setUp(self):
        self.viewer = make_user("viewer@example.com", "Val Viewer", home_point=HOME)
        self.poster = make_user("poster@example.com", "Pat Poster")

    def _solid(self, description, *, point=None, mode=None, hours=None):
        return Solid.objects.create(
            asker=self.poster,
            description=description,
            size_hours=hours,
            location_mode=mode or (LocationMode.REMOTE if point is None else LocationMode.REQUIRED),
            location_point=point,
            location_label="Somewhere" if point is not None else None,
            status=SolidStatus.OPEN,
        )

    def _get(self, **params):
        self.client.login(email="viewer@example.com", password="pw-viewer@example.com")
        return self.client.get(reverse("feed"), params)

    def test_in_person_within_radius_shown_with_distance(self):
        self._solid("Walk my dog nearby", point=NEAR)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertContains(resp, "Walk my dog nearby")
        self.assertContains(resp, "mi away")

    def test_in_person_beyond_radius_hidden(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Move a couch far away", point=FAR)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertContains(resp, "Walk my dog nearby")
        self.assertNotContains(resp, "Move a couch far away")

    def test_wider_radius_includes_far_solid(self):
        self._solid("Move a couch far away", point=FAR)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Move a couch far away")

    def test_remote_excluded_when_box_unticked(self):
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25")  # no remote param → unticked
        self.assertNotContains(resp, "Proofread my essay")

    def test_remote_shown_when_box_ticked(self):
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Proofread my essay")

    def test_no_in_person_shows_only_remote(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="none", remote="1")
        self.assertContains(resp, "Proofread my essay")
        self.assertNotContains(resp, "Walk my dog nearby")

    def test_neither_remote_nor_in_person_shows_nothing(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="none")  # both off
        self.assertNotContains(resp, "Walk my dog nearby")
        self.assertNotContains(resp, "Proofread my essay")

    def test_in_person_sorts_before_remote(self):
        self._solid("Walk my dog nearby", point=NEAR)
        self._solid("Proofread my essay", mode=LocationMode.REMOTE)
        resp = self._get(filtered="1", radius="25", remote="1")
        body = resp.content.decode()
        self.assertLess(body.index("Walk my dog nearby"), body.index("Proofread my essay"))

    def test_preferred_beyond_radius_shown_when_remote_ticked(self):
        # "Preferred in-person" is remote-eligible: a far one is reachable via the remote box.
        self._solid("Edit my resume, prefer coffee", point=FAR, mode=LocationMode.PREFERRED)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertContains(resp, "Edit my resume, prefer coffee")

    def test_preferred_beyond_radius_hidden_when_remote_unticked(self):
        # Untick remote → only nearby in-person; a far preferred ask drops out.
        self._solid("Edit my resume, prefer coffee", point=FAR, mode=LocationMode.PREFERRED)
        resp = self._get(filtered="1", radius="5")  # remote unticked
        self.assertNotContains(resp, "Edit my resume, prefer coffee")

    def test_preferred_within_radius_shown_without_box(self):
        # A nearby preferred ask still shows via proximity, box or no box.
        self._solid("Edit my resume nearby", point=NEAR, mode=LocationMode.PREFERRED)
        resp = self._get(filtered="1", radius="5")  # remote unticked
        self.assertContains(resp, "Edit my resume nearby")

    def test_required_beyond_radius_hidden_even_with_remote(self):
        # "Required in-person" is NOT remote-eligible: ticking remote must not surface a far one.
        self._solid("Move a couch, must be here", point=FAR, mode=LocationMode.REQUIRED)
        resp = self._get(filtered="1", radius="5", remote="1")
        self.assertNotContains(resp, "Move a couch, must be here")

    def test_max_hours_caps_size(self):
        self._solid("Quick two-hour help", point=NEAR, hours=2)
        self._solid("All-day ten-hour help", point=NEAR, hours=10)
        resp = self._get(filtered="1", radius="25", remote="1", max_hours="3")
        self.assertContains(resp, "Quick two-hour help")
        self.assertNotContains(resp, "All-day ten-hour help")

    def test_own_solids_excluded(self):
        # The viewer's own open ask should not appear in their feed.
        Solid.objects.create(
            asker=self.viewer, description="My own remote ask",
            location_mode=LocationMode.REMOTE, status=SolidStatus.OPEN,
        )
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "My own remote ask")

    def test_already_bid_solid_excluded(self):
        # Re-bidding is forbidden, so a solid I've bid on is dead on my feed.
        s = self._solid("Already bid on this", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=self.viewer, status=BidStatus.PENDING)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "Already bid on this")

    def test_reopened_after_release_excluded(self):
        # Assigned then released by the asker (bid canceled_by_asker), the solid
        # returns to open — but it must not reappear on the released helper's feed.
        s = self._solid("Reopened after releasing me", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=self.viewer, status=BidStatus.CANCELED_BY_ASKER)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertNotContains(resp, "Reopened after releasing me")

    def test_others_bids_do_not_hide_solid(self):
        # A different user's bid must not remove the solid from my feed.
        other = make_user("other@example.com", "Ozzy Other")
        s = self._solid("Someone else bid here", mode=LocationMode.REMOTE)
        Bid.objects.create(solid=s, bidder=other, status=BidStatus.PENDING)
        resp = self._get(filtered="1", radius="25", remote="1")
        self.assertContains(resp, "Someone else bid here")


class FeedNoHomeTests(TestCase):
    def setUp(self):
        self.viewer = make_user("nohome@example.com", "No Home")  # no home_point
        self.poster = make_user("poster@example.com", "Pat Poster")

    def _get(self):
        self.client.login(email="nohome@example.com", password="pw-nohome@example.com")
        return self.client.get(reverse("feed"))

    def test_nudge_shown_and_only_remote_visible(self):
        Solid.objects.create(
            asker=self.poster, description="An in-person ask", location_mode=LocationMode.REQUIRED,
            location_point=NEAR, location_label="Somewhere", status=SolidStatus.OPEN,
        )
        Solid.objects.create(
            asker=self.poster, description="A remote ask", location_mode=LocationMode.REMOTE,
            status=SolidStatus.OPEN,
        )
        resp = self._get()
        self.assertContains(resp, "Set your home location")
        self.assertNotContains(resp, "An in-person ask")  # no distance basis → hidden
        self.assertContains(resp, "A remote ask")
        self.assertNotContains(resp, "mi away")  # no distances without a home

    def test_preferred_visible_without_home(self):
        # Preferred is remote-eligible, so it's useful even with no home; required is not.
        Solid.objects.create(
            asker=self.poster, description="Prefer in person but remote ok",
            location_mode=LocationMode.PREFERRED, location_point=NEAR,
            location_label="Somewhere", status=SolidStatus.OPEN,
        )
        Solid.objects.create(
            asker=self.poster, description="Must be in person", location_mode=LocationMode.REQUIRED,
            location_point=FAR, location_label="Somewhere", status=SolidStatus.OPEN,
        )
        resp = self._get()
        self.assertContains(resp, "Prefer in person but remote ok")
        self.assertNotContains(resp, "Must be in person")


class FeedPaginationTests(TestCase):
    def setUp(self):
        self.viewer = make_user("viewer@example.com", "Val Viewer", home_point=HOME)
        self.poster = make_user("poster@example.com", "Pat Poster")

    def _solid(self, description, *, point=None, mode=None):
        return Solid.objects.create(
            asker=self.poster,
            description=description,
            location_mode=mode or (LocationMode.REMOTE if point is None else LocationMode.REQUIRED),
            location_point=point,
            location_label="Somewhere" if point is not None else None,
            status=SolidStatus.OPEN,
        )

    def _get(self, viewer="viewer@example.com", query=""):
        self.client.login(email=viewer, password="pw-" + viewer)
        return self.client.get(reverse("feed") + query)

    @patch("core.views.FEED_PAGE_SIZE", 2)
    def test_home_pages_across_in_person_remote_boundary(self):
        # Order: Near (~0.6mi), Far (~14mi, within radius), then Remote (null distance).
        self._solid("Near task", point=NEAR)
        self._solid("Far task", point=FAR)
        self._solid("Remote task", mode=LocationMode.REMOTE)

        resp = self._get(query="?filtered=1&radius=25&remote=1")
        body = resp.content.decode()
        self.assertIn("Near task", body)
        self.assertIn("Far task", body)
        self.assertNotIn("Remote task", body)  # bumped to page 2
        self.assertLess(body.index("Near task"), body.index("Far task"))

        nxt = _show_more(resp)
        self.assertIsNotNone(nxt)
        resp2 = self._get(query=nxt)
        body2 = resp2.content.decode()
        self.assertIn("Remote task", body2)  # the null-distance keyset boundary
        self.assertNotIn("Near task", body2)
        self.assertNotIn("Far task", body2)
        self.assertIsNone(_show_more(resp2))  # last page

    @patch("core.views.FEED_PAGE_SIZE", 2)
    def test_no_home_pages_by_recency(self):
        make_user("nohome@example.com", "No Home")
        self._solid("First posted", mode=LocationMode.REMOTE)
        self._solid("Second posted", mode=LocationMode.REMOTE)
        self._solid("Third posted", mode=LocationMode.REMOTE)

        resp = self._get(viewer="nohome@example.com")
        body = resp.content.decode()
        self.assertIn("Third posted", body)   # two newest first
        self.assertIn("Second posted", body)
        self.assertNotIn("First posted", body)

        nxt = _show_more(resp)
        self.assertIsNotNone(nxt)
        resp2 = self._get(viewer="nohome@example.com", query=nxt)
        body2 = resp2.content.decode()
        self.assertIn("First posted", body2)
        self.assertNotIn("Third posted", body2)  # no repeats across the boundary
        self.assertIsNone(_show_more(resp2))

    @patch("core.views.FEED_PAGE_SIZE", 2)
    def test_single_page_has_no_show_more(self):
        self._solid("Only task", mode=LocationMode.REMOTE)
        resp = self._get(query="?filtered=1&radius=25&remote=1")
        self.assertIsNone(_show_more(resp))

    def test_invalid_cursor_is_ignored(self):
        self._solid("A task", point=NEAR)
        resp = self._get(query="?filtered=1&radius=25&remote=1&cursor=not-valid!!")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "A task")
