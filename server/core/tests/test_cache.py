from django.test import SimpleTestCase

from core.cache import ResilientRedisCache


class ResilientRedisCacheTests(SimpleTestCase):
    """A Redis outage must behave exactly like a cache miss — never raise."""

    def setUp(self):
        # Point at a port with nothing listening: every op hits a connection error.
        self.cache = ResilientRedisCache("redis://127.0.0.1:6390/0", {})

    def test_get_returns_default_on_outage(self):
        self.assertEqual(self.cache.get("k", "SENTINEL"), "SENTINEL")
        self.assertIsNone(self.cache.get("k"))  # default default is None

    def test_writes_are_silent_noops_on_outage(self):
        # None of these may raise; return values mirror the base "did nothing" contract.
        self.assertIsNone(self.cache.set("k", "v"))
        self.assertFalse(self.cache.add("k", "v"))
        self.assertFalse(self.cache.delete("k"))
        self.assertFalse(self.cache.touch("k"))
        self.assertEqual(self.cache.set_many({"a": 1, "b": 2}), ["a", "b"])

    def test_get_many_returns_empty_on_outage(self):
        self.assertEqual(self.cache.get_many(["a", "b"]), {})
