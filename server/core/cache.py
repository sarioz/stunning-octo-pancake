"""A Redis cache backend that degrades to a cache *miss* when Redis is unreachable.

Django's built-in ``RedisCache`` raises on a Redis outage; here the cache is a pure
optimization (geocode-result dedup — see ``core.views.places_search``), so a Redis blip must
never surface as a 500. Every operation is wrapped so that on a ``redis`` connection error a
read returns the caller's ``default`` (i.e. a miss, so the caller recomputes) and a write is a
silent no-op. The failure is logged once at WARNING, not raised.
"""
import logging

from django.core.cache.backends.base import DEFAULT_TIMEOUT
from django.core.cache.backends.redis import RedisCache
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class ResilientRedisCache(RedisCache):
    def _miss(self, exc):
        logger.warning("Redis cache unavailable, treating as a miss: %s", exc)

    def get(self, key, default=None, version=None):
        try:
            return super().get(key, default, version)
        except RedisError as exc:
            self._miss(exc)
            return default

    def get_many(self, keys, version=None):
        try:
            return super().get_many(keys, version)
        except RedisError as exc:
            self._miss(exc)
            return {}

    def set(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().set(key, value, timeout, version)
        except RedisError as exc:
            self._miss(exc)
            return None

    def add(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().add(key, value, timeout, version)
        except RedisError as exc:
            self._miss(exc)
            return False

    def set_many(self, data, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().set_many(data, timeout, version)
        except RedisError as exc:
            self._miss(exc)
            return list(data)  # base contract: keys that failed to be set

    def delete(self, key, version=None):
        try:
            return super().delete(key, version)
        except RedisError as exc:
            self._miss(exc)
            return False

    def touch(self, key, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().touch(key, timeout, version)
        except RedisError as exc:
            self._miss(exc)
            return False
