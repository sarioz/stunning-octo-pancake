from .models import Notification

# How often the nav bell re-polls the unread count to keep the badge live between page
# loads. A deliberate middle: brisk enough to feel live, slow enough that idle tabs don't
# hammer the server. Rendered into the template so the client never hard-codes it.
NOTIFICATION_POLL_SECONDS = 30


def notifications(request):
    """Expose the unread-notification count (and the bell poll interval) to every template
    for the nav badge. One COUNT backed by the partial `notifications_unread_idx`; skipped
    for anonymous requests so login/marketing pages issue no query."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        "notification_unread_count": Notification.objects.filter(
            recipient=user, read_at__isnull=True
        ).count(),
        "notification_poll_ms": NOTIFICATION_POLL_SECONDS * 1000,
    }
