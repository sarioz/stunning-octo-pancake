"""Session activity middleware: cheap sliding renewal of the idle window.

Django only re-saves (and thus slides `expire_date`) when the session is modified,
so read-only activity wouldn't keep a live session alive. This slides it on any
authenticated request — but writes at most once per `SESSION_RENEW_THROTTLE`, and
never past the row's `absolute_expires_at` (the hard cap). Runs after
`AuthenticationMiddleware` so `request.user` is resolved.
"""

from django.db.models import Value
from django.db.models.functions import Least
from django.utils import timezone

from .session_policy import (
    SESSION_IDLE_DEFAULT,
    SESSION_IDLE_REMEMBER,
    SESSION_RENEW_THROTTLE,
    PERSISTENT_FLAG,
)
from .sessions import hash_key


class SessionActivityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        self._slide(request)
        return response

    def _slide(self, request):
        session = getattr(request, "session", None)
        if session is None or not session.session_key:
            return
        if not getattr(request, "user", None) or not request.user.is_authenticated:
            return

        from .models import Session

        now = timezone.now()
        idle = SESSION_IDLE_REMEMBER if session.get(PERSISTENT_FLAG) else SESSION_IDLE_DEFAULT
        # One UPDATE, only when the throttle has elapsed; the idle push is capped at
        # the hard ceiling so a long-lived session can't outlast absolute_expires_at.
        Session.objects.filter(
            session_key=hash_key(session.session_key),
            last_seen_at__lte=now - SESSION_RENEW_THROTTLE,
        ).update(
            last_seen_at=now,
            expire_date=Least("absolute_expires_at", Value(now + idle)),
        )
