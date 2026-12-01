"""Transactional email: verifying an address, password reset, change-of-address notice.

Design: design/email.md. In short:
- `User.email` is the verified address only; a new one waits in `pending_email` until the link
  in the verification email is followed.
- Verification links are stateless signed tokens over (user id, pending address): a newer
  request or a confirmation replaces `pending_email` and so kills older links.
- Reset links use Django's PasswordResetTokenGenerator (single-use: it covers the password
  hash and last login).
- Sends are synchronous. A failed send is logged and reported to the caller (never a 500).
- Per-user cooldowns are stored on the user row, so they hold across workers.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

logger = logging.getLogger(__name__)

# How long a verification link stays valid.
EMAIL_VERIFY_MAX_AGE = timedelta(hours=24)
# Minimum gap between two sends of the same kind to the same account. Caps how much one person
# can spend of the provider's monthly quota, or flood an inbox.
EMAIL_VERIFY_RESEND_COOLDOWN = timedelta(minutes=2)
PASSWORD_RESET_COOLDOWN = timedelta(minutes=2)

_VERIFY_SALT = "core.emails.verify"


def site_url(path):
    """Absolute link for an email, from the fixed SITE_ORIGIN (never the request's Host)."""
    return settings.SITE_ORIGIN + path


def _duration_text(delta):
    """'24 hours' / '1 hour' / '30 minutes': for telling people how long a link lasts."""
    minutes = int(delta.total_seconds() // 60)
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def cooling_down(sent_at, cooldown, now):
    return sent_at is not None and now - sent_at < cooldown


def _send(to, subject, template, context):
    """Render templates/emails/<template>.txt and send it. True if the backend accepted it."""
    body = render_to_string(f"emails/{template}.txt", context)
    try:
        sent = EmailMessage(subject=subject, body=body, to=[to]).send()
    except Exception:  # anymail errors, network errors: log, never crash the request
        logger.exception("Email send failed (%s)", template)
        return False
    return bool(sent)


# --- Verification -------------------------------------------------------------------------


def make_verify_token(user):
    return signing.dumps(
        {"u": str(user.pk), "e": user.pending_email}, salt=_VERIFY_SALT, compress=True
    )


def read_verify_token(token):
    """(user id, address) from a verification token, or None if it's forged, malformed or
    older than EMAIL_VERIFY_MAX_AGE. Whether it's still *current* (matches the user's
    pending_email) is the caller's check."""
    try:
        data = signing.loads(
            token, salt=_VERIFY_SALT, max_age=EMAIL_VERIFY_MAX_AGE.total_seconds()
        )
        return data["u"], data["e"]
    except (signing.BadSignature, KeyError, TypeError):
        return None


def send_verification(user):
    link = site_url(reverse("verify_email", args=[make_verify_token(user)]))
    return _send(
        user.pending_email,
        "Confirm your email for Solid",
        "verify_email",
        {"user": user, "link": link, "valid_for": _duration_text(EMAIL_VERIFY_MAX_AGE)},
    )


def send_email_changed_notice(old_address, user):
    """To the previous address, once a new one is confirmed. Best effort."""
    return _send(
        old_address,
        "Your Solid email address was changed",
        "email_changed",
        {"user": user, "new_address": user.email},
    )


# --- Password reset -------------------------------------------------------------------------


def send_password_reset(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    link = site_url(reverse("password_reset_confirm", args=[uid, token]))
    valid_for = _duration_text(timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT))
    return _send(
        user.email,
        "Reset your Solid password",
        "password_reset",
        {"user": user, "link": link, "valid_for": valid_for},
    )
