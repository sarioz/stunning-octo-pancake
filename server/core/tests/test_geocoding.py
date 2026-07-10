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

    def test_urban_neighborhood_coarsens_to_borough(self):
        # A neighborhood steps up to its borough (suburb), not the whole city.
        rec = {
            "type": "neighbourhood", "lat": "40.75", "lon": "-73.97",
            "display_name": "Midtown East, Manhattan, New York, New York, 10022, USA",
            "display_place": "Midtown East",
            "address": {"name": "Midtown East", "suburb": "Manhattan",
                        "city": "New York", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Manhattan")

    def test_suburban_town_shows_its_own_municipality(self):
        rec = {
            "type": "town", "lat": "40.98", "lon": "-73.78",
            "display_name": "Village of Scarsdale, Scarsdale, Westchester County, New York, USA",
            "display_place": "Village of Scarsdale",
            "address": {"name": "Village of Scarsdale", "city": "Scarsdale",
                        "county": "Westchester County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Scarsdale")

    def test_rural_village_shows_its_town(self):
        rec = {
            "type": "village", "lat": "42.19", "lon": "-74.78",
            "display_name": "Town of Andes, Andes, Delaware County, New York, USA",
            "display_place": "Town of Andes",
            "address": {"name": "Town of Andes", "city": "Andes",
                        "county": "Delaware County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Andes")

    def test_rural_hamlet_without_city_falls_back_to_county(self):
        # Defensive: a sparse rural address (no suburb/city/town/village) → county.
        rec = {
            "type": "hamlet", "lat": "44.0", "lon": "-73.9",
            "display_name": "Wolf Hollow, Essex County, New York, USA",
            "display_place": "Wolf Hollow",
            "address": {"name": "Wolf Hollow", "county": "Essex County", "state": "New York"},
        }
        self.assertEqual(self._label(rec), "Essex County")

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
        self.assertEqual(
            set(places[0]),
            {"display_name", "place_name", "coarse_label", "lat", "lon", "granularity"},
        )
        self.assertIn("Flushing", places[0]["display_name"])
        self.assertEqual(places[0]["place_name"], "Flushing")
        self.assertEqual(places[0]["coarse_label"], "Queens")  # neighborhood → borough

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
        self.assertEqual(out[0].display_name, "New York, USA")
        self.assertEqual(out[0].granularity, PlaceGranularity.LOCALITY)

    def test_network_error_becomes_geocoding_error(self):
        import requests

        provider = LocationIQProvider(api_key="k")
        with patch("core.geocoding.requests.get", side_effect=requests.Timeout()):
            with self.assertRaises(GeocodingError):
                provider.search("x")
