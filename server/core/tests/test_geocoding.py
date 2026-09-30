from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.geocoding import (
    GEOCODER_DAILY_BUDGET,
    GEOCODER_WINDOW_HOURS,
    GeocodingError,
    LocationIQProvider,
    PlaceCandidate,
    QuotaExceeded,
    RateLimited,
    StubProvider,
    SharedTokenBucket,
    _current_hour,
    _to_candidate,
    get_provider,
    quota_available,
    quota_used,
    record_call,
    search_places,
)
from core.models import GeocoderThrottle, GeocoderUsage, PlaceGranularity
from .factories import make_user


class GranularityMappingTests(TestCase):
    """The OSM place-type → place_granularity bucketing (the mapper the live
    provider and the stub both run records through)."""

    def _granularity(self, osm_type):
        record = {"type": osm_type, "lat": "40.0", "lon": "-73.0", "display_name": "X"}
        return _to_candidate(record).granularity

    def test_neighbourhood_and_suburb_bucket_to_neighborhood(self):
        self.assertEqual(self._granularity("suburb"), PlaceGranularity.NEIGHBORHOOD)
        self.assertEqual(self._granularity("neighbourhood"), PlaceGranularity.NEIGHBORHOOD)

    def test_city_town_village_bucket_to_locality(self):
        self.assertEqual(self._granularity("city"), PlaceGranularity.LOCALITY)
        self.assertEqual(self._granularity("town"), PlaceGranularity.LOCALITY)
        self.assertEqual(self._granularity("village"), PlaceGranularity.LOCALITY)

    def test_state_and_country_bucket_to_region(self):
        self.assertEqual(self._granularity("state"), PlaceGranularity.REGION)
        self.assertEqual(self._granularity("country"), PlaceGranularity.REGION)

    def test_unknown_type_defaults_to_finest(self):
        self.assertEqual(self._granularity("motorway"), PlaceGranularity.NEIGHBORHOOD)

    def test_coordinates_are_parsed_as_floats(self):
        c = _to_candidate({"type": "city", "lat": "40.7", "lon": "-74.0", "display_name": "NY"})
        self.assertIsInstance(c.lat, float)
        self.assertIsInstance(c.lon, float)


class CoarseLabelTests(TestCase):
    """Deriving the PUBLIC coarse label across urban / suburban / rural address
    shapes (all records real-captured from LocationIQ, tag=place:*)."""

    def _label(self, record):
        return _to_candidate(record).coarse_label

    def test_urban_neighborhood_keeps_its_name_with_borough(self):
        # An area that is itself a neighborhood keeps its name, plus the borough.
        rec = {
            "type": "neighbourhood", "lat": "40.75", "lon": "-73.97",
            "display_name": "Midtown East, Manhattan, New York, New York, 10022, USA",
            "display_place": "Midtown East",
            "address": {"name": "Midtown East", "suburb": "Manhattan",
                        "city": "New York", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Midtown East, Manhattan, New York")

    def test_address_pairs_neighbourhood_with_borough(self):
        # A street address keeps its neighborhood for usefulness, borough for context.
        rec = {
            "type": "university", "lat": "40.7485", "lon": "-73.9836",
            "display_name": "CUNY, 365, 5th Avenue, Midtown South, Manhattan, New York, USA",
            "display_place": "CUNY",
            "address": {"name": "CUNY", "house_number": "365", "road": "5th Avenue",
                        "neighbourhood": "Midtown South", "suburb": "Manhattan",
                        "city": "New York", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Midtown South, Manhattan, New York")

    def test_suburban_town_shows_its_own_municipality(self):
        rec = {
            "type": "town", "lat": "40.98", "lon": "-73.78",
            "display_name": "Village of Scarsdale, Scarsdale, Westchester County, New York, USA",
            "display_place": "Village of Scarsdale",
            "address": {"name": "Village of Scarsdale", "city": "Scarsdale",
                        "county": "Westchester County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Scarsdale, New York")

    def test_rural_village_shows_its_town(self):
        rec = {
            "type": "village", "lat": "42.19", "lon": "-74.78",
            "display_name": "Town of Andes, Andes, Delaware County, New York, USA",
            "display_place": "Town of Andes",
            "address": {"name": "Town of Andes", "city": "Andes",
                        "county": "Delaware County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Andes, New York")

    def test_rural_hamlet_context_falls_back_to_county(self):
        # Sparse rural area (no suburb/city/town/village): context falls back to county.
        rec = {
            "type": "hamlet", "lat": "44.0", "lon": "-73.9",
            "display_name": "Wolf Hollow, Essex County, New York, USA",
            "display_place": "Wolf Hollow",
            "address": {"name": "Wolf Hollow", "county": "Essex County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Wolf Hollow, Essex County, New York")

    def test_bare_municipality_gains_its_state(self):
        # The reported bug: "Glendale" alone is ambiguous — anchor it to its state.
        rec = {
            "type": "city", "lat": "34.14", "lon": "-118.25",
            "display_name": "Glendale, Los Angeles County, California, USA",
            "display_place": "Glendale",
            "address": {"name": "Glendale", "city": "Glendale",
                        "county": "Los Angeles County", "state": "California",
                        "country_code": "us"},
        }
        self.assertEqual(self._label(rec), "Glendale, California")

    def test_duplicate_city_and_state_are_deduped(self):
        # New York City: city and state share a name — don't emit "New York, New York".
        rec = {
            "type": "city", "lat": "40.71", "lon": "-74.0",
            "display_name": "New York, New York, USA", "display_place": "New York",
            "address": {"city": "New York", "state": "New York", "country_code": "us"},
        }
        self.assertEqual(self._label(rec), "New York")

    def test_non_us_anchors_on_country(self):
        # Outside the US the anchor is the country, not the state/region.
        rec = {
            "type": "suburb", "lat": "51.52", "lon": "-0.07",
            "display_name": "Shoreditch, London, England, United Kingdom",
            "display_place": "Shoreditch",
            "address": {"neighbourhood": "Shoreditch", "city": "London",
                        "state": "England", "country": "United Kingdom",
                        "country_code": "gb"},
        }
        self.assertEqual(self._label(rec), "Shoreditch, London, United Kingdom")

    def test_falls_back_to_place_name_when_address_empty(self):
        rec = {"type": "city", "lat": "1", "lon": "2",
               "display_name": "Lonelyville", "display_place": "Lonelyville", "address": {}}
        self.assertEqual(self._label(rec), "Lonelyville")


@override_settings(LOCATIONIQ_API_KEY="")
class ProviderSelectionTests(TestCase):
    def test_no_key_selects_stub(self):
        self.assertIsInstance(get_provider(), StubProvider)

    def test_key_selects_locationiq(self):
        with override_settings(LOCATIONIQ_API_KEY="sekret"):
            self.assertIsInstance(get_provider(), LocationIQProvider)

    def test_stub_substring_matches_display_name(self):
        results = search_places("brooklyn")
        self.assertTrue(results)
        self.assertTrue(all(isinstance(r, PlaceCandidate) for r in results))
        self.assertIn("Brooklyn", results[0].display_name)

    def test_stub_returns_empty_for_no_match(self):
        self.assertEqual(search_places("antarctica"), [])

    def test_areas_mode_excludes_street_address(self):
        results = search_places("5th Avenue")  # areas-only (default)
        self.assertFalse(any("365" in r.display_name for r in results))

    def test_address_mode_includes_street_address_with_coarse_label(self):
        results = search_places("5th Avenue", include_addresses=True)
        addr = [r for r in results if "365, 5th Avenue" in r.display_name]
        self.assertTrue(addr)
        # Public label hides the street but keeps the useful neighborhood + borough + state.
        self.assertEqual(addr[0].coarse_label, "Midtown South, Manhattan, New York")

    def test_region_results_are_excluded(self):
        # A pickable area must be finer than a state: region-level results drop out.
        region = {"type": "state", "lat": "43.0", "lon": "-75.0", "display_name": "New York, USA"}
        provider = StubProvider([region])
        self.assertEqual(len(provider.search("new york")), 1)  # provider yields it...
        with patch("core.geocoding.get_provider", return_value=provider):
            self.assertEqual(search_places("new york"), [])  # ...search_places filters it


@override_settings(LOCATIONIQ_API_KEY="")
class PlacesSearchViewTests(TestCase):
    def setUp(self):
        cache.clear()  # the response cache is process-global; isolate each test
        self.user = make_user("seeker@example.com", "Sam Seeker")

    def login(self):
        self.assertTrue(self.client.login(email=self.user.email, password="pw-" + self.user.email))

    def test_available_to_anonymous(self):
        # The picker runs on the signup page, before an account exists.
        resp = self.client.get(reverse("places_search"), {"q": "brooklyn"})  # not logged in
        self.assertEqual(resp.status_code, 200)
        self.assertIn("places", resp.json())

    def test_returns_candidates_as_json(self):
        self.login()
        resp = self.client.get(reverse("places_search"), {"q": "flushing"})
        self.assertEqual(resp.status_code, 200)
        places = resp.json()["places"]
        self.assertTrue(places)
        self.assertEqual(
            set(places[0]),
            {"display_name", "place_name", "coarse_label", "lat", "lon", "granularity"},
        )
        self.assertIn("Flushing", places[0]["display_name"])
        self.assertEqual(places[0]["place_name"], "Flushing")
        self.assertEqual(places[0]["coarse_label"], "Flushing, Queens, New York")  # + state anchor

    def test_short_query_skips_geocoder(self):
        self.login()
        resp = self.client.get(reverse("places_search"), {"q": "fl"})
        self.assertEqual(resp.json()["places"], [])

    def test_provider_failure_returns_503(self):
        self.login()
        with patch("core.views.search_places", side_effect=GeocodingError("boom")):
            resp = self.client.get(reverse("places_search"), {"q": "flushing"})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "unavailable")

    def test_rate_limited_returns_503(self):
        self.login()
        with patch("core.views.search_places", side_effect=RateLimited("x")):
            resp = self.client.get(reverse("places_search"), {"q": "flushing"})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "rate_limited")

    def test_quota_exhausted_returns_503(self):
        self.login()
        with patch("core.views.search_places", side_effect=QuotaExceeded("x")):
            resp = self.client.get(reverse("places_search"), {"q": "flushing"})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "quota_exhausted")

    def test_repeated_query_served_from_cache(self):
        self.login()
        with patch("core.views.search_places", return_value=[]) as sp:
            self.client.get(reverse("places_search"), {"q": "brooklyn"})
            self.client.get(reverse("places_search"), {"q": "brooklyn"})
        self.assertEqual(sp.call_count, 1)  # second request hit the cache

    def test_addresses_flag_reaches_geocoder(self):
        self.login()
        with patch("core.views.search_places", return_value=[]) as sp:
            self.client.get(reverse("places_search"), {"q": "5th avenue", "addresses": "1"})
        _, kwargs = sp.call_args
        self.assertTrue(kwargs["include_addresses"])

    def test_area_and_address_modes_cache_separately(self):
        self.login()
        with patch("core.views.search_places", return_value=[]) as sp:
            self.client.get(reverse("places_search"), {"q": "5th avenue"})
            self.client.get(reverse("places_search"), {"q": "5th avenue", "addresses": "1"})
        self.assertEqual(sp.call_count, 2)  # different modes, different cache keys


class LocationIQProviderTests(TestCase):
    """Exercise the live provider's request/parse path with the network mocked."""

    def setUp(self):
        GeocoderUsage.objects.all().delete()  # isolate from any leaked usage rows
        # A generous bucket so the per-second throttle never interferes with these
        # parse/error assertions (its own behavior is covered in SharedTokenBucketTests).
        patcher = patch("core.geocoding._BUCKET", SharedTokenBucket(rate=1000, capacity=1000))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_maps_response_records(self):
        fake = [
            {"type": "city", "lat": "40.7", "lon": "-74.0", "display_name": "New York, USA"}
        ]
        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get") as get:
            get.return_value.json.return_value = fake
            get.return_value.raise_for_status.return_value = None
            out = provider.search("new york")
        self.assertEqual(out[0].display_name, "New York, USA")
        self.assertEqual(out[0].granularity, PlaceGranularity.LOCALITY)

    def test_network_error_becomes_geocoding_error(self):
        import requests

        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get", side_effect=requests.Timeout()):
            with self.assertRaises(GeocodingError):
                provider.search("x")

    def test_over_budget_raises_before_touching_network(self):
        GeocoderUsage.objects.create(hour=_current_hour(), count=GEOCODER_DAILY_BUDGET)
        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get") as get:
            with self.assertRaises(QuotaExceeded):
                provider.search("anything")
            get.assert_not_called()  # quota spent → no upstream call


T0 = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)


class SharedTokenBucketTests(TestCase):
    """The per-second outbound throttle: DB-backed so all workers share one bucket,
    driven by an injected clock."""

    def _clock(self, now):
        return lambda: T0 + timedelta(seconds=now[0])

    def test_depletes_then_refills_over_time(self):
        now = [0.0]
        bucket = SharedTokenBucket(rate=2, capacity=2, clock=self._clock(now))
        self.assertTrue(bucket.try_acquire())
        self.assertTrue(bucket.try_acquire())
        self.assertFalse(bucket.try_acquire())  # burst spent
        now[0] = 1.0  # a second later the bucket has refilled
        self.assertTrue(bucket.try_acquire())

    def test_refill_is_capped_at_capacity(self):
        now = [0.0]
        bucket = SharedTokenBucket(rate=2, capacity=2, clock=self._clock(now))
        bucket.try_acquire()  # initialize the row at t=0
        now[0] = 100.0  # long idle must not accrue more than capacity
        self.assertTrue(bucket.try_acquire())
        self.assertTrue(bucket.try_acquire())
        self.assertFalse(bucket.try_acquire())

    def test_separate_instances_share_one_budget(self):
        # Two bucket objects stand in for two gunicorn workers: the second must see the
        # first one's spend, so N workers can't multiply the allowed rate.
        now = [0.0]
        worker_a = SharedTokenBucket(rate=1, capacity=1, clock=self._clock(now))
        worker_b = SharedTokenBucket(rate=1, capacity=1, clock=self._clock(now))
        self.assertTrue(worker_a.try_acquire())
        self.assertFalse(worker_b.try_acquire())  # the shared token is already spent
        now[0] = 1.0
        self.assertTrue(worker_b.try_acquire())

    def test_backwards_clock_does_not_drain_or_refill(self):
        now = [10.0]
        bucket = SharedTokenBucket(rate=1, capacity=1, clock=self._clock(now))
        self.assertTrue(bucket.try_acquire())
        now[0] = 5.0  # clock stepped back
        self.assertFalse(bucket.try_acquire())
        self.assertEqual(GeocoderThrottle.objects.get().tokens, 0.0)


class DailyQuotaTests(TestCase):
    """The rolling-window daily budget backed by hourly tallies."""

    def setUp(self):
        GeocoderUsage.objects.all().delete()  # isolate from any leaked usage rows

    def test_record_call_increments_current_hour_bucket(self):
        record_call()
        record_call()
        row = GeocoderUsage.objects.get(hour=_current_hour())
        self.assertEqual(row.count, 2)

    def test_quota_used_sums_within_window(self):
        GeocoderUsage.objects.create(hour=_current_hour(), count=10)
        GeocoderUsage.objects.create(hour=_current_hour() - timedelta(hours=1), count=5)
        self.assertEqual(quota_used(), 15)

    def test_buckets_outside_window_are_excluded(self):
        stale = _current_hour() - timedelta(hours=GEOCODER_WINDOW_HOURS + 1)
        GeocoderUsage.objects.create(hour=stale, count=9999)
        self.assertEqual(quota_used(), 0)
        self.assertTrue(quota_available())

    def test_quota_unavailable_at_budget(self):
        GeocoderUsage.objects.create(hour=_current_hour(), count=GEOCODER_DAILY_BUDGET)
        self.assertFalse(quota_available())
