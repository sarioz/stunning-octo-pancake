"""Geocoding adapter.

A thin seam over an external geocoder so the rest of the app depends only on
``search_places(q) -> list[PlaceCandidate]``. LocationIQ (OSM-based) backs
production; a stub of recorded responses backs keyless dev and the test suite,
so tests never touch the network. Swappable to self-hosted Photon later behind
this same interface. OSM data requires ODbL attribution wherever results show.
"""

import time
from datetime import timedelta
from dataclasses import dataclass

import requests
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

from .models import GeocoderThrottle, GeocoderUsage, PlaceGranularity

# LocationIQ's free tier caps at 2 requests per second (as of 2026-07-10), shared
# across the whole app (one key). An outbound token bucket keeps our live-call rate
# deliberately below that ceiling for headroom. The bucket lives in Postgres
# (`GeocoderThrottle`), so these limits hold for the whole deployment no matter how many
# gunicorn workers or web replicas run; the view's response cache already absorbs most
# repeated prefixes, so few calls reach here at all.
GEOCODER_RATE_PER_SEC = 1
GEOCODER_BURST = 1

# Places are stable, so autocomplete responses cache long enough to collapse a
# typing session and share popular areas across users, short enough to pick up
# OSM edits. Keyed by normalized query in the view.
GEOCODE_CACHE_SECONDS = 60 * 60

# LocationIQ's free tier also caps total volume at 5000 requests/day (as of
# 2026-07-10). Its reset semantics are undocumented to us, so we assume the worst
# case (a rolling window) and tally live calls in hourly buckets, enforcing our own
# outbound budget — set clearly below the provider cap — over a window slightly
# longer than a day for extra headroom.
GEOCODER_DAILY_BUDGET = 4000
GEOCODER_WINDOW_HOURS = 26

# Boot gate: geocoding is load-bearing (home address at signup, any non-remote solid), so a
# server that can't reach the geocoder is booting broken. At startup we make a few real calls,
# spaced out, and refuse to boot if none succeed — a negligible slice of the daily budget.
GEOCODER_BOOT_CHECK_ATTEMPTS = 3
GEOCODER_BOOT_CHECK_SPACING_SECONDS = 2
GEOCODER_BOOT_CHECK_QUERY = "New York"


class GeocodingError(Exception):
    """The provider was unreachable or returned an unusable response."""


class RateLimited(GeocodingError):
    """Our own outbound throttle refused the call to stay under the per-second ceiling."""


class QuotaExceeded(GeocodingError):
    """The rolling-window daily budget is spent; skip the live call entirely."""


class SharedTokenBucket:
    """Token bucket whose state is the `GeocoderThrottle` singleton row, read and written
    under a row lock — so it is shared (and correctly serialized) across threads, gunicorn
    workers, and web replicas alike. `clock` returns an aware datetime; injectable for
    deterministic tests."""

    def __init__(self, rate, capacity, clock=timezone.now):
        self.rate = rate
        self.capacity = capacity
        self._clock = clock

    def try_acquire(self, tokens=1):
        with transaction.atomic():
            now = self._clock()
            row, _ = GeocoderThrottle.objects.select_for_update().get_or_create(
                pk=1, defaults={"tokens": float(self.capacity), "updated_at": now}
            )
            # max(0, …): a clock that steps backwards must not drain the bucket.
            elapsed = max(0.0, (now - row.updated_at).total_seconds())
            row.tokens = min(float(self.capacity), row.tokens + elapsed * self.rate)
            row.updated_at = now
            acquired = row.tokens >= tokens
            if acquired:
                row.tokens -= tokens
            row.save(update_fields=["tokens", "updated_at"])
            return acquired


_BUCKET = SharedTokenBucket(GEOCODER_RATE_PER_SEC, GEOCODER_BURST)


def _current_hour():
    return timezone.now().replace(minute=0, second=0, microsecond=0)


def quota_used():
    """Live calls tallied over the trailing rolling window."""
    since = timezone.now() - timedelta(hours=GEOCODER_WINDOW_HOURS)
    return GeocoderUsage.objects.filter(hour__gte=since).aggregate(n=Sum("count"))["n"] or 0


def quota_available():
    return quota_used() < GEOCODER_DAILY_BUDGET


def record_call():
    """Atomically bump the current UTC hour's tally (INSERT … ON CONFLICT)."""
    table = GeocoderUsage._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f'INSERT INTO "{table}" (hour, count) VALUES (%s, 1) '
            f'ON CONFLICT (hour) DO UPDATE SET count = "{table}".count + 1',
            [_current_hour()],
        )


@dataclass(frozen=True)
class PlaceCandidate:
    display_name: str  # full breadcrumb, shown in the picker dropdown
    place_name: str  # the area's own name, e.g. "Midtown East" (PRIVATE precise-ish)
    coarse_label: str  # derived PUBLIC coarse label, e.g. "Manhattan"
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


def _region_anchor(address):
    """A state (US) or country (elsewhere) to anchor a label so a bare municipality name
    isn't ambiguous (which "Glendale"?). Strictly coarser than anything already in the
    label, so it disambiguates without ever revealing more precision."""
    if (address.get("country_code") or "").lower() == "us":
        return address.get("state")
    return address.get("country") or address.get("state")


def _coarse_label(address, granularity, place_name):
    """The PUBLIC label: a neighborhood-level name, its borough/city for context, and a
    state/country anchor (e.g. "Midtown East, Manhattan, New York" / "Glendale, California").
    Coarse enough to hide a doorstep, never finer than the neighborhood; the region anchor
    only makes it coarser. Components are de-duplicated, so we never emit "New York, New York".

    The neighborhood name comes from the `neighbourhood` field for a street address (whose own
    name is the building), or from the pick's own name for an area that is itself a
    neighborhood. A locality pick shows its municipality; both then gain the region anchor."""
    if granularity == str(PlaceGranularity.NEIGHBORHOOD):
        context_chain = ("suburb", "city", "town", "village", "county")
    else:  # locality
        context_chain = ("city", "town", "village", "county")
    context = next((address[k] for k in context_chain if address.get(k)), None)
    local = address.get("neighbourhood")
    if not local and granularity == str(PlaceGranularity.NEIGHBORHOOD) and not address.get(
        "house_number"
    ):
        local = place_name  # the pick is itself a neighborhood — keep its name
    parts = []
    for part in (local, context, _region_anchor(address)):
        if part and part.casefold() not in {p.casefold() for p in parts}:
            parts.append(part)
    return ", ".join(parts) or place_name


def _to_candidate(item):
    """Map one raw LocationIQ autocomplete record to a PlaceCandidate."""
    granularity = str(_GRANULARITY_BY_TYPE.get(item.get("type"), PlaceGranularity.NEIGHBORHOOD))
    address = item.get("address") or {}
    place_name = (
        item.get("display_place")
        or address.get("name")
        or item["display_name"].split(",")[0].strip()
    )
    return PlaceCandidate(
        display_name=item["display_name"],
        place_name=place_name,
        coarse_label=_coarse_label(address, granularity, place_name),
        lat=float(item["lat"]),
        lon=float(item["lon"]),
        granularity=granularity,
    )


def _is_address_record(item):
    """A street-level result (has a house number) vs. an area."""
    return bool((item.get("address") or {}).get("house_number"))


class GeocodingProvider:
    def search(self, q, include_addresses=False):
        raise NotImplementedError


class LocationIQProvider(GeocodingProvider):
    """Live LocationIQ autocomplete. Areas only by default (``tag=place:*`` — no
    doorsteps); ``include_addresses`` lifts that so a precise street address can be
    picked (used for a solid's start point, not for home)."""

    # Region-pinned host for now (vs the global api.locationiq.com); swap if needed.
    ENDPOINT = "https://us1.locationiq.com/v1/autocomplete"

    def __init__(self, api_key, timeout=4):
        self.api_key = api_key
        self.timeout = timeout

    def search(self, q, include_addresses=False):
        if not _BUCKET.try_acquire():
            raise RateLimited("geocoder outbound rate limit")
        if not quota_available():
            raise QuotaExceeded("geocoder daily budget spent")
        record_call()  # about to hit the network — this counts against the budget
        params = {"key": self.api_key, "q": q, "limit": 6, "dedupe": 1}
        if not include_addresses:
            params["tag"] = "place:*"  # areas only, not house/road results
        try:
            resp = requests.get(self.ENDPOINT, params=params, timeout=self.timeout)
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

    def search(self, q, include_addresses=False):
        ql = q.lower()
        matches = [r for r in self._records if ql in r["display_name"].lower()]
        if not include_addresses:  # mirror the live tag=place:* filter
            matches = [r for r in matches if not _is_address_record(r)]
        return [_to_candidate(r) for r in matches]


# Real LocationIQ autocomplete records (captured 2026-07-10, tag=place:*), spanning
# the selectable granularities for the NY-area mockup cast.
STUB_RECORDS = [
    {
        "type": "neighbourhood",
        "lat": "40.7598219",
        "lon": "-73.9724708",
        "display_name": "Midtown East, Manhattan, New York, New York, 10022, USA",
        "display_place": "Midtown East",
        "address": {"name": "Midtown East", "suburb": "Manhattan", "city": "New York",
                    "state": "New York", "postcode": "10022", "country_code": "us"},
    },
    {
        "type": "neighbourhood",
        "lat": "40.6834364",
        "lon": "-73.9412488",
        "display_name": "Bedford-Stuyvesant, Brooklyn, New York, New York, 11216, USA",
        "display_place": "Bedford-Stuyvesant",
        "address": {"name": "Bedford-Stuyvesant", "suburb": "Brooklyn", "city": "New York",
                    "state": "New York", "postcode": "11216", "country_code": "us"},
    },
    {
        "type": "quarter",
        "lat": "40.7654301",
        "lon": "-73.8174291",
        "display_name": "Flushing, Queens, New York, New York, 11354, USA",
        "display_place": "Flushing",
        "address": {"name": "Flushing", "suburb": "Queens", "city": "New York",
                    "state": "New York", "postcode": "11354", "country_code": "us"},
    },
    {
        "type": "city",
        "lat": "40.7127281",
        "lon": "-74.0060152",
        "display_name": "New York, New York, New York, 10007, USA",
        "display_place": "New York",
        "address": {"name": "New York", "city": "New York", "state": "New York",
                    "postcode": "10007", "country_code": "us"},
    },
    # Suburban town (Westchester) — a locality that coarsens to its own municipality.
    {
        "type": "town",
        "lat": "40.9884",
        "lon": "-73.7857",
        "display_name": "Village of Scarsdale, Scarsdale, Westchester County, New York, 10583, USA",
        "display_place": "Village of Scarsdale",
        "address": {"name": "Village of Scarsdale", "city": "Scarsdale",
                    "county": "Westchester County", "state": "New York",
                    "postcode": "10583", "country_code": "us"},
    },
    # Rural small town (high-desert West Texas), far from any metro.
    {
        "type": "town",
        "lat": "30.3096",
        "lon": "-104.0206",
        "display_name": "Marfa, Marfa, Presidio County, Texas, 79843, USA",
        "display_place": "Marfa",
        "address": {"name": "Marfa", "city": "Marfa", "county": "Presidio County",
                    "state": "Texas", "postcode": "79843", "country_code": "us"},
    },
    # Rural village (Catskills) — OSM `village` type.
    {
        "type": "village",
        "lat": "42.1901",
        "lon": "-74.7802",
        "display_name": "Town of Andes, Andes, Delaware County, New York, 13731, USA",
        "display_place": "Town of Andes",
        "address": {"name": "Town of Andes", "city": "Andes", "county": "Delaware County",
                    "state": "New York", "postcode": "13731", "country_code": "us"},
    },
    # A street address (has house_number) — only offered when include_addresses.
    # Public label keeps the neighborhood + borough + state; the full address stays private to
    # the asker (who may share it with the chosen helper in the conversation).
    {
        "type": "university",
        "lat": "40.74851885",
        "lon": "-73.98363927",
        "display_name": "CUNY Graduate School and University Center, 365, 5th Avenue, Midtown South, Manhattan, New York, New York, 10016, USA",
        "display_place": "CUNY Graduate School and University Center",
        "address": {"name": "CUNY Graduate School and University Center", "house_number": "365",
                    "road": "5th Avenue", "neighbourhood": "Midtown South", "suburb": "Manhattan",
                    "city": "New York", "state": "New York", "postcode": "10016",
                    "country_code": "us"},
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


def search_places(q, include_addresses=False):
    """Autocomplete a free-text place query into PlaceCandidates, dropping any
    result coarser than a locality (see the region-exclusion rule above).
    ``include_addresses`` allows street-level results (a solid's precise start)."""
    candidates = get_provider().search(q, include_addresses=include_addresses)
    return [c for c in candidates if c.granularity != _REGION]


def boot_check_geocoder(allow_stub, sleep=time.sleep):
    """Verify a live geocoder call can actually be made, for the startup gate. Returns
    ``(ok: bool, message: str)``; the caller turns a False into a non-zero exit so the
    server refuses to boot.

    - No key (stub provider): pass only if ``allow_stub`` (dev, or an explicit opt-in);
      otherwise fail — running real traffic on the recorded fixtures is a broken prod.
    - Real provider: try up to ``GEOCODER_BOOT_CHECK_ATTEMPTS`` live calls,
      ``GEOCODER_BOOT_CHECK_SPACING_SECONDS`` apart, and pass on the first that returns
      results. A spent daily budget passes (the key is valid — don't crash-loop until the
      window frees); auth/network failures and empty results fail after all retries.
    """
    provider = get_provider()
    if isinstance(provider, StubProvider):
        if allow_stub:
            return True, "geocoder: running on the recorded stub (no live geocoding)"
        return (
            False,
            "LOCATIONIQ_API_KEY is not set. Geocoding is required for signup home "
            "addresses and non-remote solids; set a real key, or set GEOCODER_ALLOW_STUB=1 "
            "to run on the limited recorded stub.",
        )

    last = ""
    for attempt in range(1, GEOCODER_BOOT_CHECK_ATTEMPTS + 1):
        try:
            results = provider.search(GEOCODER_BOOT_CHECK_QUERY)
            if results:
                return True, f"geocoder: live call OK ({len(results)} results)"
            last = "provider returned no results for a known-good query"
        except QuotaExceeded:
            return True, "geocoder: key valid but daily budget spent — booting anyway"
        except GeocodingError as exc:  # also covers RateLimited (a subclass)
            last = str(exc) or exc.__class__.__name__
        if attempt < GEOCODER_BOOT_CHECK_ATTEMPTS:
            sleep(GEOCODER_BOOT_CHECK_SPACING_SECONDS)
    return (
        False,
        f"geocoder unreachable after {GEOCODER_BOOT_CHECK_ATTEMPTS} attempts: {last}",
    )
