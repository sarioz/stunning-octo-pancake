from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from core.geocoding import (
    GEOCODER_BOOT_CHECK_ATTEMPTS,
    GeocodingError,
    QuotaExceeded,
    RateLimited,
    StubProvider,
    boot_check_geocoder,
)


class _FakeProvider:
    """A non-stub provider whose search() replays a scripted list of results/exceptions."""

    def __init__(self, script):
        self._script = script
        self.calls = 0

    def search(self, q, include_addresses=False):
        self.calls += 1
        item = self._script[min(self.calls - 1, len(self._script) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


def _patch_provider(provider):
    return patch("core.geocoding.get_provider", return_value=provider)


class BootCheckTests(SimpleTestCase):
    def test_live_success_first_try(self):
        provider = _FakeProvider([["a-result"]])
        sleep = Mock()
        with _patch_provider(provider):
            ok, _ = boot_check_geocoder(allow_stub=False, sleep=sleep)
        self.assertTrue(ok)
        self.assertEqual(provider.calls, 1)
        sleep.assert_not_called()  # no retries needed

    def test_retries_then_succeeds(self):
        provider = _FakeProvider([GeocodingError("boom"), ["a-result"]])
        sleep = Mock()
        with _patch_provider(provider):
            ok, _ = boot_check_geocoder(allow_stub=False, sleep=sleep)
        self.assertTrue(ok)
        self.assertEqual(provider.calls, 2)
        sleep.assert_called_once()

    def test_fails_after_all_attempts(self):
        provider = _FakeProvider([RateLimited("slow down")])  # always raises
        sleep = Mock()
        with _patch_provider(provider):
            ok, msg = boot_check_geocoder(allow_stub=False, sleep=sleep)
        self.assertFalse(ok)
        self.assertEqual(provider.calls, GEOCODER_BOOT_CHECK_ATTEMPTS)
        self.assertEqual(sleep.call_count, GEOCODER_BOOT_CHECK_ATTEMPTS - 1)  # no sleep after last
        self.assertIn("unreachable", msg)

    def test_empty_results_is_a_failure(self):
        provider = _FakeProvider([[]])  # known-good query returning nothing = something's off
        with _patch_provider(provider):
            ok, _ = boot_check_geocoder(allow_stub=False, sleep=Mock())
        self.assertFalse(ok)

    def test_quota_exhausted_boots_anyway(self):
        # A spent budget means the key is valid; don't crash-loop until the window frees.
        provider = _FakeProvider([QuotaExceeded("spent")])
        sleep = Mock()
        with _patch_provider(provider):
            ok, msg = boot_check_geocoder(allow_stub=False, sleep=sleep)
        self.assertTrue(ok)
        self.assertEqual(provider.calls, 1)  # no retry
        sleep.assert_not_called()
        self.assertIn("budget", msg)

    def test_stub_rejected_when_not_allowed(self):
        with _patch_provider(StubProvider([])):
            ok, msg = boot_check_geocoder(allow_stub=False, sleep=Mock())
        self.assertFalse(ok)
        self.assertIn("LOCATIONIQ_API_KEY", msg)

    def test_stub_accepted_when_allowed(self):
        with _patch_provider(StubProvider([])):
            ok, _ = boot_check_geocoder(allow_stub=True, sleep=Mock())
        self.assertTrue(ok)


class CheckGeocoderCommandTests(SimpleTestCase):
    @override_settings(DEBUG=False, GEOCODER_ALLOW_STUB=False)
    def test_command_exits_nonzero_on_failure(self):
        with _patch_provider(StubProvider([])):  # no key, stub not allowed
            with self.assertRaises(CommandError):
                call_command("check_geocoder")

    @override_settings(DEBUG=True)
    def test_command_passes_with_stub_in_debug(self):
        with _patch_provider(StubProvider([])):
            call_command("check_geocoder")  # must not raise
