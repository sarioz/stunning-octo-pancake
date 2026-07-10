"""Geocoding adapter.

A thin seam over an external geocoder so the rest of the app depends only on
``search_places(q) -> list[PlaceCandidate]``. LocationIQ (OSM-based) backs
production; a stub of recorded responses backs keyless dev and the test suite,
so tests never touch the network. Swappable to self-hosted Photon later behind
this same interface. OSM data requires ODbL attribution wherever results show.
"""

from dataclasses import dataclass

import requests
from django.conf import settings

from .models import PlaceGranularity


class GeocodingError(Exception):
    """The provider was unreachable or returned an unusable response."""


@dataclass(frozen=True)
class PlaceCandidate:
    label: str  # display, e.g. "Midtown East, Manhattan, New York"
    lat: float
    lon: float
    granularity: str  # one of PlaceGranularity values


# OSM/LocationIQ place `type` → our coarse granularity buckets. Anything not
# listed (street/house-level or unknown) buckets to the finest, `neighborhood`.
_GRANULARITY_BY_TYPE = {
    "neighbourhood": PlaceGranularity.NEIGHBORHOOD,
    "suburb": PlaceGranularity.NEIGHBORHOOD,
    "quarter": PlaceGranularity.NEIGHBORHOOD,
    "hamlet": PlaceGranularity.NEIGHBORHOOD,
    "residential": PlaceGranularity.NEIGHBORHOOD,
    "city": PlaceGranularity.LOCALITY,
    "town": PlaceGranularity.LOCALITY,
    "village": PlaceGranularity.LOCALITY,
    "municipality": PlaceGranularity.LOCALITY,
    "county": PlaceGranularity.REGION,
    "state_district": PlaceGranularity.REGION,
    "state": PlaceGranularity.REGION,
    "region": PlaceGranularity.REGION,
    "province": PlaceGranularity.REGION,
    "country": PlaceGranularity.REGION,
}


def _to_candidate(item):
    """Map one raw LocationIQ autocomplete record to a PlaceCandidate."""
    granularity = _GRANULARITY_BY_TYPE.get(item.get("type"), PlaceGranularity.NEIGHBORHOOD)
    return PlaceCandidate(
        label=item["display_name"],
        lat=float(item["lat"]),
        lon=float(item["lon"]),
        granularity=str(granularity),
    )


class GeocodingProvider:
    def search(self, q):
        raise NotImplementedError


class LocationIQProvider(GeocodingProvider):
    """Live LocationIQ autocomplete. Restricted to place-type results (no
    street addresses) — we only ever want an area, not a doorstep."""

    ENDPOINT = "https://api.locationiq.com/v1/autocomplete"

    def __init__(self, api_key, timeout=4):
        self.api_key = api_key
        self.timeout = timeout

    def search(self, q):
        try:
            resp = requests.get(
                self.ENDPOINT,
                params={
                    "key": self.api_key,
                    "q": q,
                    "limit": 6,
                    "dedupe": 1,
                    "tag": "place:*",  # areas only, not house/road results
                },
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise GeocodingError(str(exc)) from exc
        return [_to_candidate(item) for item in data]


class StubProvider(GeocodingProvider):
    """Recorded LocationIQ records for keyless dev + tests; no network.

    Holds raw response-shaped dicts and runs them through the same
    ``_to_candidate`` mapper the live provider uses, so the parsing/granularity
    path is exercised identically. Substring match on the display name stands
    in for the real autocomplete.
    """

    def __init__(self, records):
        self._records = records

    def search(self, q):
        ql = q.lower()
        return [_to_candidate(r) for r in self._records if ql in r["display_name"].lower()]


# Real LocationIQ autocomplete records (captured 2026-07-10, tag=place:*), spanning
# the selectable granularities for the NY-area mockup cast.
STUB_RECORDS = [
    {
        "type": "neighbourhood",
        "lat": "40.7598219",
        "lon": "-73.9724708",
        "display_name": "Midtown East, Manhattan, New York, New York, 10022, USA",
    },
    {
        "type": "neighbourhood",
        "lat": "40.6834364",
        "lon": "-73.9412488",
        "display_name": "Bedford-Stuyvesant, Brooklyn, New York, New York, 11216, USA",
    },
    {
        "type": "quarter",
        "lat": "40.7654301",
        "lon": "-73.8174291",
        "display_name": "Flushing, Queens, New York, New York, 11354, USA",
    },
    {
        "type": "city",
        "lat": "40.7127281",
        "lon": "-74.0060152",
        "display_name": "New York, New York, New York, 10007, USA",
    },
]

# A pickable area must be finer than a US state — region-level results (state,
# country, county…) are never offered as a selectable place.
_REGION = str(PlaceGranularity.REGION)


def get_provider():
    key = getattr(settings, "LOCATIONIQ_API_KEY", "")
    if key:
        return LocationIQProvider(key)
    return StubProvider(STUB_RECORDS)


def search_places(q):
    """Autocomplete a free-text place query into PlaceCandidates, dropping any
    result coarser than a locality (see the region-exclusion rule above)."""
    return [c for c in get_provider().search(q) if c.granularity != _REGION]
