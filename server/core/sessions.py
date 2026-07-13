"""Custom database session engine (``SESSION_ENGINE = "core.sessions"``).

Extends Django's DB backend so the cookie carries the raw session key but the DB
stores only its **hash** (a leak can't reconstruct live cookies), and each row
carries the policy columns from `design/data-model.md`: `user` (per-user revoke),
`persistent` (remember-me idle window), and `absolute_expires_at` (hard cap,
enforced on every load). Django's session/auth middleware, `login`/`logout`, and
`update_session_auth_hash` keep working unchanged on top of this.
"""

import hashlib
import logging
from datetime import datetime

from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore as DBStore
from django.core.exceptions import SuspiciousOperation
from django.utils import timezone

from .session_policy import PERSISTENT_FLAG, SESSION_ABSOLUTE_TTL

# Session-dict keys. The absolute cap is pinned at creation so it is preserved (never
# slid) across the full-row rewrites Django does on every save. ip/user_agent ride in
# the session dict too (set at login) so those saves don't reset them — the engine has
# no request handle of its own.
ABSOLUTE_KEY = "_absolute_expires_at"
IP_KEY = "_client_ip"
UA_KEY = "_user_agent"


def hash_key(raw):
    """The DB lookup value for a cookie's raw session key."""
    return hashlib.sha256(raw.encode()).hexdigest()


class SessionStore(DBStore):
    @classmethod
    def get_model_class(cls):
        from .models import Session

        return Session

    def _get_session_from_db(self):
        now = timezone.now()
        try:
            return self.model.objects.get(
                session_key=hash_key(self.session_key),
                expire_date__gt=now,            # sliding idle expiry
                absolute_expires_at__gt=now,    # hard cap — never extended
            )
        except (self.model.DoesNotExist, SuspiciousOperation) as e:
            if isinstance(e, SuspiciousOperation):
                logging.getLogger("django.security.%s" % e.__class__.__name__).warning(str(e))
            self._session_key = None

    def exists(self, session_key):
        return self.model.objects.filter(session_key=hash_key(session_key)).exists()

    def delete(self, session_key=None):
        if session_key is None:
            if self.session_key is None:
                return
            session_key = self.session_key
        self.model.objects.filter(session_key=hash_key(session_key)).delete()

    def create_model_instance(self, data):
        # Pin the absolute cap on first write; reuse it verbatim thereafter so a save
        # (or cycle_key on login / password change) can't slide the ceiling forward.
        data.setdefault(ABSOLUTE_KEY, (timezone.now() + SESSION_ABSOLUTE_TTL).isoformat())
        return self.model(
            session_key=hash_key(self._get_or_create_session_key()),
            session_data=self.encode(data),
            expire_date=self.get_expiry_date(),
            user_id=data.get(SESSION_KEY) or None,  # SESSION_KEY = _auth_user_id (None if anon)
            persistent=bool(data.get(PERSISTENT_FLAG, False)),
            absolute_expires_at=datetime.fromisoformat(data[ABSOLUTE_KEY]),
            last_seen_at=timezone.now(),
            ip=data.get(IP_KEY) or None,
            user_agent=data.get(UA_KEY) or None,
        )
