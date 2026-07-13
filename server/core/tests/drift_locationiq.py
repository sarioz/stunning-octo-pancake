"""Opt-in integration suite: does the LIVE LocationIQ service still agree with our
recorded ``STUB_RECORDS``?

The fast unit suite runs entirely against the stub and never touches the network
(see test_geocoding.py). That stub can silently go stale if LocationIQ changes the
shape or values of its autocomplete responses. This suite re-runs the canonical
fixtures against the real service and checks that each still maps — through the same
``_to_candidate`` pipeline the app uses — to the PlaceCandidate we recorded. A
failure means the live service drifted: refresh the matching entry in STUB_RECORDS.

It is deliberately NOT part of the normal run:
  * the filename has no ``test_`` prefix, so Django's default discovery
    (pattern ``test*.py``) skips it; and
  * even when named explicitly it self-skips unless LIVE_LOCATIONIQ_TESTS=1 and a
    real API key is configured — so an accidental invocation makes zero live calls.

Run it explicitly from server/ (needs LOCATIONIQ_API_KEY in server/.env; --keepdb
because the solid DB role can't CREATE the test database):

    LIVE_LOCATIONIQ_TESTS=1 .venv/bin/python3 manage.py test core.tests.drift_locationiq --keepdb
"""

import os
import sys
import time
import unittest

from django.conf import settings
from django.test import TestCase

from core.geocoding import STUB_RECORDS, LocationIQProvider, _to_candidate

LIVE_ENABLED = os.environ.get("LIVE_LOCATIONIQ_TESTS") == "1"

# LocationIQ's free tier allows 2 req/sec (as of 2026-07-10); we space live probes
# far enough apart to stay politely under that and to let the outbound token bucket
# refill between calls, at the cost of a slow (~40s) but rarely-run suite.
MIN_SECONDS_BETWEEN_PROBES = 5

# How far a live result may sit from the recorded coordinates and still count as the
# "same" place (degrees). Loose enough to absorb OSM centroid refinements, tight
# enough that a wholesale relocation reads as drift. ~0.05° ≈ 5 km near NYC.
COORD_TOLERANCE_DEG = 0.05

# Each canonical fixture: the query a user might type, the recorded stub it should
# resolve to (keyed by its display_place), and whether street addresses are in scope.
# Covers every entry in STUB_RECORDS: the four NYC-area areas, a suburban town, two
# rural localities, and the one street address (the CUNY building on 5th Avenue).
CANONICAL_PROBES = [
    ("Midtown East, Manhattan", "Midtown East", False),
    ("Bedford-Stuyvesant, Brooklyn", "Bedford-Stuyvesant", False),
    ("Flushing, Queens", "Flushing", False),
    ("New York City", "New York", False),
    ("Scarsdale, New York", "Village of Scarsdale", False),
    ("Marfa, Texas", "Marfa", False),
    ("Andes, New York", "Town of Andes", False),
    ("365 5th Avenue, Manhattan", "CUNY Graduate School and University Center", True),
]


def _record(display_place):
    for r in STUB_RECORDS:
        if r.get("display_place") == display_place:
            return r
    raise KeyError(f"no STUB_RECORDS entry with display_place={display_place!r}")


@unittest.skipUnless(
    LIVE_ENABLED,
    "opt-in: set LIVE_LOCATIONIQ_TESTS=1 (and a real LOCATIONIQ_API_KEY) to probe the live service",
)
class LocationIQDriftTests(TestCase):
    """Compare live LocationIQ autocomplete against the recorded stub fixtures."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not settings.LOCATIONIQ_API_KEY:
            raise unittest.SkipTest(
                "LIVE_LOCATIONIQ_TESTS is set but LOCATIONIQ_API_KEY is empty; "
                "add the key to server/.env to run the drift suite"
            )

    def setUp(self):
        self.provider = LocationIQProvider(settings.LOCATIONIQ_API_KEY)
        self._last_probe_at = None

    @staticmethod
    def _dist(candidate, expected):
        return ((candidate.lat - expected.lat) ** 2 + (candidate.lon - expected.lon) ** 2) ** 0.5

    def _match(self, live, expected):
        """The live candidate for the recorded place: prefer a same-name result,
        else the nearest one — but only if it sits within the coordinate tolerance."""
        pool = [c for c in live if c.place_name == expected.place_name] or live
        best = min(pool, key=lambda c: self._dist(c, expected), default=None)
        if best is None or self._dist(best, expected) > COORD_TOLERANCE_DEG:
            return None
        return best

    def _probe(self, query, include_addresses):
        """Rate-limited live call: hold each probe ≥ MIN_SECONDS_BETWEEN_PROBES apart."""
        if self._last_probe_at is not None:
            wait = MIN_SECONDS_BETWEEN_PROBES - (time.monotonic() - self._last_probe_at)
            if wait > 0:
                time.sleep(wait)
        try:
            return self.provider.search(query, include_addresses=include_addresses)
        finally:
            self._last_probe_at = time.monotonic()

    def test_stub_records_match_live_service(self):
        total = len(CANONICAL_PROBES)
        for i, (query, display_place, include_addresses) in enumerate(CANONICAL_PROBES, start=1):
            # Progress: probes are spaced seconds apart, so surface which one is in
            # flight rather than leaving the runner silent for the whole suite.
            print(f"  [{i}/{total}] probing {query!r}...", file=sys.stderr, flush=True)
            expected = _to_candidate(_record(display_place))
            live = self._probe(query, include_addresses)
            with self.subTest(query=query):
                match = self._match(live, expected)
                self.assertIsNotNone(
                    match,
                    f"No live result near recorded {display_place!r} for query {query!r}; "
                    f"LocationIQ may have moved or renamed it — refresh STUB_RECORDS.",
                )
                # The fields the app actually derives and depends on.
                self.assertEqual(
                    match.granularity, expected.granularity,
                    f"granularity drift for {display_place!r}: refresh its STUB_RECORDS type.",
                )
                self.assertEqual(
                    match.place_name, expected.place_name,
                    f"place_name drift for {display_place!r}: refresh STUB_RECORDS.",
                )
                self.assertEqual(
                    match.coarse_label, expected.coarse_label,
                    f"coarse_label drift for {display_place!r}: the address fields we build "
                    f"the public label from changed — refresh STUB_RECORDS.",
                )
