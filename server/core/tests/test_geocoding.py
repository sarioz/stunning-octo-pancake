from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.geocoding import (
    GeocodingError,
    LocationIQProvider,
    PlaceCandidate,
    StubProvider,
    _to_candidate,
    get_provider,
    search_places,
)
from core.models import PlaceGranularity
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

    def test_city_buckets_to_locality(self):
        self.assertEqual(self._granularity("city"), PlaceGranularity.LOCALITY)

    def test_state_and_country_bucket_to_region(self):
        self.assertEqual(self._granularity("state"), PlaceGranularity.REGION)
        self.assertEqual(self._granularity("country"), PlaceGranularity.REGION)

    def test_unknown_type_defaults_to_finest(self):
        self.assertEqual(self._granularity("motorway"), PlaceGranularity.NEIGHBORHOOD)

    def test_coordinates_are_parsed_as_floats(self):
        c = _to_candidate({"type": "city", "lat": "40.7", "lon": "-74.0", "display_name": "NY"})
        self.assertIsInstance(c.lat, float)
        self.assertIsInstance(c.lon, float)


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
        self.assertIn("Brooklyn", results[0].label)

    def test_stub_returns_empty_for_no_match(self):
        self.assertEqual(search_places("antarctica"), [])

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
        self.user = make_user("seeker@example.com", "Sam Seeker")

    def login(self):
        self.assertTrue(self.client.login(email=self.user.email, password="pw-" + self.user.email))

    def test_requires_login(self):
        resp = self.client.get(reverse("places_search"), {"q": "brooklyn"})
        self.assertEqual(resp.status_code, 302)  # redirect to login

    def test_returns_candidates_as_json(self):
        self.login()
        resp = self.client.get(reverse("places_search"), {"q": "flushing"})
        self.assertEqual(resp.status_code, 200)
        places = resp.json()["places"]
        self.assertTrue(places)
        self.assertEqual(set(places[0]), {"label", "lat", "lon", "granularity"})
        self.assertIn("Flushing", places[0]["label"])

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


class LocationIQProviderTests(TestCase):
    """Exercise the live provider's request/parse path with the network mocked."""

    def test_maps_response_records(self):
        fake = [
            {"type": "city", "lat": "40.7", "lon": "-74.0", "display_name": "New York, USA"}
        ]
        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get") as get:
            get.return_value.json.return_value = fake
            get.return_value.raise_for_status.return_value = None
            out = provider.search("new york")
        self.assertEqual(out[0].label, "New York, USA")
        self.assertEqual(out[0].granularity, PlaceGranularity.LOCALITY)

    def test_network_error_becomes_geocoding_error(self):
        import requests

        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get", side_effect=requests.Timeout()):
            with self.assertRaises(GeocodingError):
                provider.search("x")
