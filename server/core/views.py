import base64
import ipaddress
import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import LoginView as BaseLoginView
from django.contrib.auth.views import PasswordResetConfirmView
from django.contrib.gis.db.models.functions import Distance as GeoDistance
from django.contrib.gis.measure import D
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Sum, When
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from django.core.cache import cache

from .cloudflare_access import access_enabled
from .collectibles import earned_solids
from . import emails
from .forms import (
    AddEmailForm,
    BidForm,
    DeactivateAccountForm,
    EditProfileForm,
    LoginForm,
    PasswordResetRequestForm,
    ReportForm,
    ResetPasswordForm,
    ResolveForm,
    SignupForm,
    SolidForm,
)
from .session_policy import PERSISTENT_FLAG, SESSION_IDLE_REMEMBER
from .sessions import IP_KEY, UA_KEY, hash_key
from .geocoding import (
    GEOCODE_CACHE_SECONDS,
    GeocodingError,
    QuotaExceeded,
    RateLimited,
    search_places,
)
from .models import (
    CONVERSATION_GRACE_DAYS,
    SOLID_DEFAULT_EXPIRY_DAYS,
    Bid,
    BidStatus,
    Conversation,
    LocationMode,
    Message,
    Notification,
    NotificationType,
    Report,
    Session,
    Solid,
    SolidStatus,
    User,
    UserBlock,
    WithdrawnReason,
)


# Feed filter presets (miles / person-hours) mirrored from mockups/feed.html.
METERS_PER_MILE = 1609.344
FEED_RADIUS_PRESETS_MI = (5, 10, 25, 50)
FEED_DEFAULT_RADIUS_MI = 50
FEED_HOURS_PRESETS = (1, 3, 6, 12)
FEED_PAGE_SIZE = 20  # keyset page size (server-fixed; no client-tunable limit)
NOTIFICATIONS_PAGE_SIZE = 50  # most-recent slice shown on the notifications page


# The body /healthz returns when healthy. Deliberately a word that appears on no other page (in
# particular not on Cloudflare's Access login page, which a redirect would land on), so the uptime
# monitor's keyword check can't be satisfied by anything but this view.
HEALTHZ_OK_BODY = "solid-healthy"


def healthz(request):
    """Liveness check for Render's health checks and the uptime monitor: HEALTHZ_OK_BODY if the
    app can reach its database, 503 otherwise. Exempt from the Cloudflare Access check (see
    core.cloudflare_access) and deliberately reveals nothing beyond up/down."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return HttpResponse("db unavailable", status=503, content_type="text/plain")
    return HttpResponse(HEALTHZ_OK_BODY, content_type="text/plain")


def landing(request):
    if request.user.is_authenticated:
        return redirect("feed")
    return render(request, "landing.html")


def signup(request):
    home_picker = {}
    if request.method == "POST":
        form = SignupForm(request.POST)
        if form.is_valid():
            try:
                # Savepoint: clean_username's uniqueness check can lose a race with a concurrent
                # signup for the same username; the UNIQUE constraint is the real guard, so
                # surface its violation as the same form error rather than a 500.
                with transaction.atomic():
                    user = form.save()
            except IntegrityError:
                form.add_error("username", "That username is taken.")
            else:
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                # The one-time "tetrahedron moment": only a fresh signup may see /welcome/.
                request.session[WELCOME_PENDING_KEY] = True
                return redirect("welcome")
        home_picker = _picker_from_post(request.POST, "home")
    else:
        form = SignupForm()
    return render(request, "signup.html", {"form": form, "home_picker": home_picker})


# Session flag set by signup and consumed by the welcome page, so it's shown exactly once.
WELCOME_PENDING_KEY = "_welcome_pending"


@login_required
def welcome(request):
    """The "tetrahedron moment": the acknowledgment after signup (create-style actions get
    one — see DECISIONS.md). Joining earns the first Platonic solid; the page names it, says
    there are four more firsts to collect (no counter or progress — see
    design/platonic-solids.md), and leads with asking for help.

    Shown once, straight after signup: the flag signup sets is consumed here, and any other
    visit redirects to the feed — by then the member may already have other solids, which
    would make "your first solid" and "four more to collect" wrong."""
    if not request.session.pop(WELCOME_PENDING_KEY, False):
        return redirect("feed")
    return render(request, "welcome.html")


def _client_ip(request):
    """The client's IP for the session audit columns, or None if it can't be trusted/parsed.

    When Cloudflare Access is enforced, every request that got this far carried a valid Access
    token, i.e. came through Cloudflare, so Cloudflare's CF-Connecting-IP is the visitor's
    address (with Cloudflare + Render both proxying, X-Forwarded-For's last hop would be
    Cloudflare's edge). Otherwise X-Forwarded-For is consulted only behind our own reverse
    proxy (settings.BEHIND_TLS_PROXY), and then only its LAST hop — the address that proxy
    appended; earlier hops are supplied by the client and trivially spoofed. Otherwise
    REMOTE_ADDR. The result is validated, since the value lands in an inet column and a
    malformed header must not break login."""
    raw = request.META.get("REMOTE_ADDR")
    if access_enabled() and request.headers.get("Cf-Connecting-Ip"):
        raw = request.headers["Cf-Connecting-Ip"].strip()
    elif getattr(settings, "BEHIND_TLS_PROXY", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            raw = hops[-1]
    try:
        return str(ipaddress.ip_address(raw))
    except (TypeError, ValueError):
        return None


class LoginView(BaseLoginView):
    """Login with a remember-me choice: checked → the persistent idle window,
    unchecked → a browser-session cookie (windows named in core.session_policy).
    Also stamps the session with client ip/UA for the audit columns (see
    core.sessions.create_model_instance)."""

    form_class = LoginForm
    template_name = "login.html"

    def form_valid(self, form):
        response = super().form_valid(form)  # auth login: rotates the session key
        session = self.request.session
        if form.cleaned_data.get("remember_me"):
            session[PERSISTENT_FLAG] = True
            session.set_expiry(int(SESSION_IDLE_REMEMBER.total_seconds()))
        else:
            session[PERSISTENT_FLAG] = False
            session.set_expiry(0)  # browser-session cookie; idle window = SESSION_COOKIE_AGE
        session[IP_KEY] = _client_ip(self.request)
        session[UA_KEY] = (self.request.META.get("HTTP_USER_AGENT") or "")[:500]
        return response


@csrf_exempt
@require_POST
def log_out(request):
    """Log out without a CSRF check, so a page left open from before the last sign-in (whose
    token is stale, since login rotates it) can still log out. Nothing to protect: the session
    cookie is SameSite=Lax, so a cross-site POST arrives without it and logs no one out, and
    the worst case would only be ending a session. Django's LogoutView can't be exempted (its
    dispatch re-applies csrf_protect)."""
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


def csrf_failure(request, reason=""):
    """CSRF_FAILURE_VIEW: a plain explanation in place of Django's bare 403. The usual cause is
    a form on a page loaded before the latest sign-in. Django logs `reason` already. The link
    back is the Referer only when it points at this site."""
    referer = request.META.get("HTTP_REFERER", "")
    back_url = (
        referer
        if referer
        and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        else reverse("feed" if request.user.is_authenticated else "landing")
    )
    return render(request, "csrf_failure.html", {"back_url": back_url}, status=403)


def _feed_include_remote(request):
    """Whether to include remote solids. A fresh load (no filter submitted) defaults
    to on; once the form is submitted, an unchecked box omits the param entirely."""
    if request.GET.get("filtered") != "1":
        return True
    return request.GET.get("remote") == "1"


def _feed_radius_mi(request):
    """Selected max distance in miles, or None for 'No in-person solids'."""
    raw = request.GET.get("radius")
    if raw is None:  # fresh load
        return FEED_DEFAULT_RADIUS_MI
    if raw in ("", "none"):
        return None
    try:
        val = int(raw)
    except ValueError:
        return FEED_DEFAULT_RADIUS_MI
    return val if val in FEED_RADIUS_PRESETS_MI else FEED_DEFAULT_RADIUS_MI


def _feed_max_hours(request):
    """Selected size cap in person-hours, or None for 'Any'."""
    raw = request.GET.get("max_hours", "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _encode_feed_cursor(solid, home):
    """Opaque keyset cursor for the last row on a page. Carries the sort key:
    (created_at, id) always, plus distance in meters in the home regime (None for
    remote solids, which sort last)."""
    payload = {"t": solid.created_at.isoformat(), "i": str(solid.id)}
    if home is not None:
        payload["d"] = solid.distance.m if solid.distance is not None else None
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode()


def _decode_feed_cursor(raw):
    """Decode a cursor back to its dict, or None if it's missing/garbage (→ page 1)."""
    if not raw:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(raw.encode()))
    except (ValueError, TypeError):
        return None


def _feed_keyset_q(cursor, home):
    """A Q matching rows strictly after the cursor row in the active ordering.
    Returns None if the cursor doesn't fit the current regime (→ ignore it)."""
    t = parse_datetime(cursor.get("t", ""))
    i = cursor.get("i")
    if t is None or i is None:
        return None
    older = Q(created_at__lt=t) | Q(created_at=t, id__lt=i)  # -created_at, -id tiebreak
    if home is None:
        return older
    if "d" not in cursor:  # home now set but cursor came from the no-home regime
        return None
    d = cursor["d"]
    if d is None:  # cursor row was remote (null distance) → only later remote rows
        return Q(location_point__isnull=True) & older
    dm = D(m=d)
    # finite-distance cursor: farther in-person rows, ties broken by recency, then remote.
    return Q(distance__gt=dm) | (Q(distance=dm) & older) | Q(location_point__isnull=True)


def _walled_user_ids(user):
    """IDs of users walled off from `user` by a block in either direction — a block is
    stored one-way but enforced symmetrically. Used to hide each party from the other
    across feed, solid detail, bidding, and reporting."""
    made = UserBlock.objects.filter(blocker=user).values_list("blocked_id", flat=True)
    received = UserBlock.objects.filter(blocked=user).values_list("blocker_id", flat=True)
    return set(made) | set(received)


def notify(recipient, notif_type, actor, solid=None, bid=None, conversation=None):
    """Create one in-app notification. Called only from user-action views (never the shared
    `_apply_*` cascade helpers), so block-driven and moderator/deactivation-driven transitions
    stay silent by construction. A user never notifies themselves (e.g. resolving your own
    solid) — that's guarded here so callers don't each repeat the check."""
    if recipient is None or recipient.id == actor.id:
        return None
    return Notification.objects.create(
        recipient=recipient, actor=actor, type=notif_type,
        solid=solid, bid=bid, conversation=conversation,
    )


@login_required
def feed(request):
    now = timezone.now()
    home = request.user.home_point

    include_remote = _feed_include_remote(request)
    radius_mi = _feed_radius_mi(request)
    max_hours = _feed_max_hours(request)

    base = (
        Solid.objects.filter(status=SolidStatus.OPEN)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .exclude(asker=request.user)  # your own asks live under "My solids"
        # Already bid on it? Re-bidding is forbidden however the bid ended (incl.
        # an asker reopening after releasing you), so the feed action is dead.
        .exclude(bids__bidder=request.user)
        # Hide asks from anyone walled off by a block (in either direction).
        .exclude(asker_id__in=_walled_user_ids(request.user))
        .select_related("asker")
    )
    if max_hours is not None:
        base = base.filter(size_hours__lte=max_hours)

    # Remote-eligible = can be done without being there: pure remote OR "preferred in-person"
    # (where in-person is preferred but remote is acceptable). Only `required` is in-person-only.
    remote_eligible = [LocationMode.REMOTE, LocationMode.PREFERRED]
    if home is None:
        # No home_point → can't rank or filter in-person asks by distance. Surface the
        # remote-eligible asks (doable from anywhere) and nudge them to set a home.
        solids = base.filter(location_mode__in=remote_eligible).order_by("-created_at", "-id")
    else:
        base = base.annotate(distance=GeoDistance("location_point", home))
        loc_q = Q()
        if include_remote:
            loc_q |= Q(location_mode__in=remote_eligible)
        if radius_mi is not None:
            loc_q |= Q(
                location_point__isnull=False,
                location_point__dwithin=(home, D(m=radius_mi * METERS_PER_MILE)),
            )
        if not loc_q:  # neither remote nor in-person requested → nothing to show
            solids = base.none()
        else:
            # In-person by ascending distance first, then remote (null distance).
            # Ties (equal distance, and the whole null-distance remote group) fall
            # through to reverse-chronological; -id is a final exact tiebreaker.
            solids = base.filter(loc_q).order_by(
                F("distance").asc(nulls_last=True), "-created_at", "-id"
            )

    # Keyset pagination: advance past the cursor row, fetch one extra to detect a
    # next page, then build a "Show more" URL that carries the current filters.
    cursor = _decode_feed_cursor(request.GET.get("cursor"))
    if cursor is not None:
        keyset_q = _feed_keyset_q(cursor, home)
        if keyset_q is not None:
            solids = solids.filter(keyset_q)

    rows = list(solids[: FEED_PAGE_SIZE + 1])
    has_more = len(rows) > FEED_PAGE_SIZE
    rows = rows[:FEED_PAGE_SIZE]

    next_url = None
    if has_more:
        params = request.GET.copy()
        params["cursor"] = _encode_feed_cursor(rows[-1], home)
        next_url = "?" + params.urlencode()

    return render(
        request,
        "feed.html",
        {
            "solids": rows,
            "next_url": next_url,
            "nudge_home": home is None,
            "include_remote": include_remote,
            "radius_mi": radius_mi,
            "max_hours": max_hours,
            "radius_presets": FEED_RADIUS_PRESETS_MI,
            "hours_presets": FEED_HOURS_PRESETS,
        },
    )


def places_search(request):
    """Autocomplete proxy for the place picker (profile home + solid location).

    Intentionally open to anonymous callers — the picker runs on the signup page,
    before an account exists. Abuse is bounded by the same layers that protect the
    upstream budget: a short-TTL response cache keyed by the normalized query
    (most keystrokes never reach the geocoder), a per-second token bucket, and a
    rolling daily quota. (Per-IP throttling is a possible later hardening.)"""
    q = request.GET.get("q", "").strip()
    if len(q) < 3:  # too short to be worth a geocoder round-trip
        return JsonResponse({"places": []})

    include_addresses = request.GET.get("addresses") == "1"
    cache_key = f"geocode:{'addr' if include_addresses else 'area'}:{q.lower()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse({"places": cached})

    try:
        candidates = search_places(q, include_addresses=include_addresses)
    except RateLimited:
        return JsonResponse({"places": [], "error": "rate_limited"}, status=503)
    except QuotaExceeded:
        return JsonResponse({"places": [], "error": "quota_exhausted"}, status=503)
    except GeocodingError:
        return JsonResponse({"places": [], "error": "unavailable"}, status=503)

    places = [
        {
            "display_name": c.display_name,
            "place_name": c.place_name,
            "coarse_label": c.coarse_label,
            "lat": c.lat,
            "lon": c.lon,
            "granularity": c.granularity,
        }
        for c in candidates
    ]
    cache.set(cache_key, places, GEOCODE_CACHE_SECONDS)
    return JsonResponse({"places": places})


@login_required
def profile(request, user_id):
    person = get_object_or_404(User, pk=user_id, is_active=True)
    is_self = person.id == request.user.id

    # Existence-hiding: if they've blocked me, their profile 404s (I can't reach them).
    # If I've blocked them, I still see it — in a blocked state, with an unblock control.
    i_blocked = them_blocked_me = False
    if not is_self:
        i_blocked = UserBlock.objects.filter(blocker=request.user, blocked=person).exists()
        them_blocked_me = UserBlock.objects.filter(blocker=person, blocked=request.user).exists()
        if them_blocked_me:
            raise Http404

    # History is derived, not stored (no counters to drift) — see data-model.md.
    completed = Bid.objects.filter(bidder=person, status=BidStatus.FULFILLED).aggregate(
        n=Count("id"), hours=Sum("solid__actual_hours")
    )
    resolved = Solid.objects.filter(asker=person, status=SolidStatus.RESOLVED).aggregate(
        n=Count("id"), hours=Sum("actual_hours")
    )

    return render(
        request,
        "profile.html",
        {
            "person": person,
            "is_self": is_self,
            "i_blocked": i_blocked,
            "collection": earned_solids(person),
            "completed_count": completed["n"] or 0,
            "completed_hours": completed["hours"] or 0,
            "resolved_count": resolved["n"] or 0,
            "resolved_hours": resolved["hours"] or 0,
        },
    )


def _home_picker_from_user(user):
    point = user.home_point
    return {
        "display": user.home_place_name or "",  # the full pick (address or area)
        "lat": point.y if point else "",
        "lon": point.x if point else "",
        "granularity": user.home_granularity or "",
        "place_name": user.home_place_name or "",
        "coarse_label": user.home_label or "",
    }


def _picker_from_post(data, prefix):
    # Reflect the submitted pick (or the raw typed text) back on an invalid POST.
    return {
        "display": (
            data.get(f"{prefix}_display_name")
            or data.get(f"{prefix}_place_name")
            or data.get(f"{prefix}_query", "")
        ),
        "lat": data.get(f"{prefix}_lat", ""),
        "lon": data.get(f"{prefix}_lon", ""),
        "granularity": data.get(f"{prefix}_granularity", ""),
        "place_name": data.get(f"{prefix}_place_name", ""),
        "coarse_label": data.get(f"{prefix}_label", ""),
    }


@login_required
def edit_profile(request):
    if request.method == "POST":
        form = EditProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated.")
            return redirect("profile", user_id=request.user.id)
        home_picker = _picker_from_post(request.POST, "home")
    else:
        form = EditProfileForm(instance=request.user)
        home_picker = _home_picker_from_user(request.user)
    return render(request, "edit_profile.html", {"form": form, "home_picker": home_picker})


@login_required
def account(request):
    """Account & security hub: read-only username + links to the sensitive actions."""
    return render(request, "account.html")


@login_required
def change_password(request):
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            form.save()
            # Changing the password rotates the session-auth hash (invalidating other
            # sessions on their next request); re-prime the current one so we stay in,
            # then eagerly delete the user's other session rows now.
            update_session_auth_hash(request, form.user)
            Session.objects.filter(user=request.user).exclude(
                session_key=hash_key(request.session.session_key)
            ).delete()
            messages.success(request, "Password changed. Other sessions have been signed out.")
            return redirect("account")
    else:
        form = PasswordChangeForm(request.user)
    return render(request, "change_password.html", {"form": form})


# --- Email: add/verify, password reset (design/email.md) --------------------------------

EMAIL_SEND_FAILED_MSG = "We couldn't send the email right now. Please try again later."
EMAIL_COOLDOWN_MSG = "We just sent you an email. Please wait a couple of minutes before asking again."


def _send_pending_verification(user, now):
    """Send the verification email for user.pending_email (user row locked by the caller).
    Returns "sent", "cooldown" or "failed"; on "sent" the caller saves the user.

    If another account has already verified the address, nothing is sent but the outcome is
    still "sent": the page must look the same either way, so it reveals nothing about other
    accounts (confirming would fail anyway: `email` is UNIQUE)."""
    if emails.cooling_down(user.pending_email_sent_at, emails.EMAIL_VERIFY_RESEND_COOLDOWN, now):
        return "cooldown"
    taken = User.objects.filter(email=user.pending_email).exclude(pk=user.pk).exists()
    if not taken and not emails.send_verification(user):
        return "failed"
    user.pending_email_sent_at = now
    return "sent"


@login_required
def add_email(request):
    """Add or change the account's email: it's held as pending until the link is followed;
    any current verified address keeps working meanwhile."""
    form = AddEmailForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=request.user.pk)
            # The cooldown applies across addresses too, so alternating between two can't
            # flood either inbox.
            user.pending_email = form.cleaned_data["email"]
            outcome = _send_pending_verification(user, timezone.now())
            if outcome == "sent":
                user.save(update_fields=["pending_email", "pending_email_sent_at"])
        if outcome == "sent":
            messages.success(
                request,
                f"Check {form.cleaned_data['email']} for a link to confirm it.",
            )
            return redirect("account")
        messages.error(request, EMAIL_COOLDOWN_MSG if outcome == "cooldown" else EMAIL_SEND_FAILED_MSG)
    return render(request, "add_email.html", {"form": form})


@login_required
@require_POST
def resend_verification(request):
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not user.pending_email:
            return redirect("account")
        outcome = _send_pending_verification(user, timezone.now())
        if outcome == "sent":
            user.save(update_fields=["pending_email_sent_at"])
    if outcome == "sent":
        messages.success(request, f"We sent a new link to {user.pending_email}.")
    else:
        messages.error(request, EMAIL_COOLDOWN_MSG if outcome == "cooldown" else EMAIL_SEND_FAILED_MSG)
    return redirect("account")


def verify_email(request, token):
    """Follow a verification link: the pending address becomes the verified one. No login
    needed (the signed token names the account); a link is only good while it matches the
    account's current pending address."""
    after = "account" if request.user.is_authenticated else "login"
    parsed = emails.read_verify_token(token)
    if parsed is None:
        messages.error(request, "That link is invalid or has expired. You can send a new one from Account & security.")
        return redirect(after)
    user_id, address = parsed
    now = timezone.now()
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=user_id, is_active=True).first()
        if user is None or user.pending_email != address:
            messages.error(request, "That link is no longer valid: it was replaced by a newer one, or already used.")
            return redirect(after)
        old_address = user.email
        user.email, user.email_verified_at = address, now
        user.pending_email = user.pending_email_sent_at = None
        try:
            with transaction.atomic():
                user.save(update_fields=["email", "email_verified_at", "pending_email", "pending_email_sent_at"])
        except IntegrityError:  # another account verified it first
            User.objects.filter(pk=user.pk).update(pending_email=None, pending_email_sent_at=None)
            messages.error(request, "That address is already in use on another account.")
            return redirect(after)
        # The address is now taken: drop other accounts' unconfirmed claims on it.
        User.objects.filter(pending_email=address).exclude(pk=user.pk).update(
            pending_email=None, pending_email_sent_at=None
        )
    if old_address and old_address != address:
        emails.send_email_changed_notice(old_address, user)  # best effort; logged on failure
    messages.success(request, f"Email confirmed: {address}.")
    return redirect(after)


def password_reset_request(request):
    """Ask for a reset link by username or email. The answer is the same whether or not an
    account matches, has a verified email, is cooling down, or the send failed: no
    enumeration. (A failure is logged.)"""
    form = PasswordResetRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        match = form.matching_user()
        if match is not None:
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=match.pk)
                now = timezone.now()
                if not emails.cooling_down(user.password_reset_sent_at, emails.PASSWORD_RESET_COOLDOWN, now):
                    if emails.send_password_reset(user):
                        user.password_reset_sent_at = now
                        user.save(update_fields=["password_reset_sent_at"])
        messages.success(
            request,
            "If that matches an account with a confirmed email address, we've sent it a link "
            "to reset the password. If nothing arrives in a few minutes, check your spam "
            "folder or try again later.",
        )
        return redirect("login")
    return render(request, "password_reset.html", {"form": form})


class ResetPasswordConfirmView(PasswordResetConfirmView):
    """Django's reset-link view (it moves the token out of the URL before showing the form,
    and the token is single-use by construction), plus: deactivated accounts can't reset, and
    a reset signs the account out everywhere."""

    form_class = ResetPasswordForm
    template_name = "password_reset_confirm.html"
    success_url = reverse_lazy("login")

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        return user if user is not None and user.is_active else None

    def form_valid(self, form):
        response = super().form_valid(form)
        Session.objects.filter(user=form.user).delete()
        messages.success(self.request, "Your password has been reset. Sign in with your new password.")
        return response


@login_required
def deactivate_account(request):
    if request.method == "POST":
        form = DeactivateAccountForm(request.user, request.POST)
        if form.is_valid():
            user = request.user
            now = timezone.now()
            with transaction.atomic():
                # Close everything still live so nothing dangles for a counterparty.
                deactivate_user(user, now)
                logout(request)  # also flush this request's session object + cookie
            messages.success(request, "Your account has been deactivated.")
            # Land on the sign-in page (not the anonymous marketing hero, which would
            # invite a just-deactivated user to sign up again).
            return redirect("login")
    else:
        form = DeactivateAccountForm(request.user)
    return render(request, "deactivate_account.html", {"form": form})


@login_required
@require_POST
def logout_everywhere(request):
    """Revoke every session for the user (this device included) — one delete on the
    per-user-indexed session table."""
    Session.objects.filter(user=request.user).delete()
    logout(request)
    messages.success(request, "Signed out on all devices.")
    return redirect("login")


@login_required
def my_solids(request):
    # One lookup of the caller's conversations, keyed by the bid they anchor to,
    # so both asks and bids can link to a thread without per-row queries.
    convo_by_bid = {
        c.bid_id: c
        for c in Conversation.objects.filter(Q(asker=request.user) | Q(helper=request.user))
    }

    def convo_info(bid_id):
        # id + whether it's still writable, so the UI can label Message vs View conversation.
        convo = convo_by_bid.get(bid_id)
        return {"id": convo.id, "writable": convo.is_writable()} if convo else None

    status_rank = Case(
        When(status=SolidStatus.OPEN, then=0),
        When(status=SolidStatus.IN_PROGRESS, then=1),
        When(status=SolidStatus.RESOLVED, then=2),
        When(status=SolidStatus.WITHDRAWN, then=3),
        output_field=IntegerField(),
    )
    asks = (
        Solid.objects.filter(asker=request.user)
        .annotate(
            pending_bids=Count("bids", filter=Q(bids__status=BidStatus.PENDING)),
            status_rank=status_rank,
        )
        .select_related("chosen_bid__bidder")
        .order_by("status_rank", "-created_at")
    )
    ask_rows = [
        {"solid": s, "pending_bids": s.pending_bids, "convo": convo_info(s.chosen_bid_id)}
        for s in asks
    ]

    my_bids = (
        Bid.objects.filter(bidder=request.user)
        .select_related("solid__asker")
        .order_by("-created_at")
    )
    bid_rows = [{"bid": b, "convo": convo_info(b.id)} for b in my_bids]

    return render(request, "my_solids.html", {"ask_rows": ask_rows, "bid_rows": bid_rows})


@login_required
def new_solid(request):
    location_picker = {}
    if request.method == "POST":
        form = SolidForm(request.POST)
        if form.is_valid():
            solid = form.save(commit=False)
            solid.asker = request.user
            solid.save()
            messages.success(
                request,
                f"Your ask is live — it stays open until {solid.expires_at:%b %-d, %Y}.",
            )
            return redirect("feed")
        location_picker = _picker_from_post(request.POST, "location")
    else:
        form = SolidForm()
    return render(request, "new.html", {"form": form, "location_picker": location_picker})


@login_required
def solid_detail(request, solid_id):
    solid = get_object_or_404(
        Solid.objects.select_related("asker", "chosen_bid__bidder"), pk=solid_id
    )
    is_asker = solid.asker_id == request.user.id
    # A walled asker's solid is hidden from you (and vice versa) — 404, don't confirm it.
    if not is_asker and solid.asker_id in _walled_user_ids(request.user):
        raise Http404
    # The precise start location is the asker's to reveal: it's shown only to the asker,
    # who shares it with the chosen helper in the conversation when they're comfortable
    # (see share_location). Choosing a bid no longer auto-reveals the exact spot.
    context = {
        "solid": solid,
        "is_asker": is_asker,
        "can_see_precise": is_asker,
    }
    if is_asker:
        # Chosen bid first (it's what the asker cares about), then the rest newest-first.
        # `reported` flags bids the asker already has an open report against.
        # A moderator-removed bid is hidden from the asker entirely (its note is the
        # reportable content); the bidder still sees a stub in their own history.
        context["bids"] = (
            solid.bids.select_related("bidder")
            .exclude(status=BidStatus.REMOVED_BY_ADMIN)
            .annotate(
                is_chosen=Case(
                    When(pk=solid.chosen_bid_id, then=0),
                    default=1,
                    output_field=IntegerField(),
                ),
                reported=Exists(
                    Report.objects.filter(
                        reporter=request.user, bid=OuterRef("pk"), handled_at__isnull=True
                    )
                ),
            )
            .order_by("is_chosen", "-created_at")
        )
    else:
        my_bid = solid.bids.filter(bidder=request.user).first()
        context["my_bid"] = my_bid
        # A lapsed ask is presented as expired, so it offers no bid form (place_bid agrees).
        context["can_bid"] = (
            my_bid is None and solid.status == SolidStatus.OPEN and not solid.is_lapsed
        )
        context["bid_form"] = BidForm()
        # Suppress the "Report this ask" link once they've filed an open report on it.
        context["reported_ask"] = Report.objects.filter(
            reporter=request.user, solid=solid, handled_at__isnull=True
        ).exists()

    # Surface the conversation to its participants once a bid is chosen.
    if solid.chosen_bid_id:
        convo = Conversation.objects.filter(bid_id=solid.chosen_bid_id).first()
        if convo and convo.is_participant(request.user):
            context["conversation"] = convo
    return render(request, "detail.html", context)


@login_required
@require_POST
def place_bid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id == request.user.id:
        return HttpResponseForbidden("You can't bid on your own solid.")
    if solid.asker_id in _walled_user_ids(request.user):
        raise Http404  # walled: the solid is invisible to you, so bidding 404s too

    form = BidForm(request.POST)
    if not form.is_valid():
        return redirect("solid_detail", solid_id=solid.id)

    with transaction.atomic():
        # Lock the solid so a bid can't land on it mid-transition (e.g. while it's being
        # chosen or withdrawn), and so a double-submit serializes behind the first insert.
        solid = _lock_solid(solid.id)
        # A lapsed ask is presented as already expired, so it takes no new bids even
        # before the sweep has withdrawn it.
        if solid.status != SolidStatus.OPEN or solid.is_lapsed:
            messages.error(request, "This solid is no longer open for bids.")
            return redirect("solid_detail", solid_id=solid.id)
        if solid.bids.filter(bidder=request.user).exists():
            messages.error(request, "You've already bid on this solid.")
            return redirect("solid_detail", solid_id=solid.id)
        bid = form.save(commit=False)
        bid.solid = solid
        bid.bidder = request.user
        bid.save()
        notify(
            solid.asker, NotificationType.BID_PLACED,
            actor=request.user, solid=solid, bid=bid,
        )
    messages.success(request, "Your bid is in. You'll hear back if it's chosen.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def choose_bid(request, bid_id):
    bid = get_object_or_404(Bid.objects.select_related("solid"), pk=bid_id)
    if bid.solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can choose a bid.")

    with transaction.atomic():
        # Re-check under the locks: two concurrent chooses (or a double-submit) must not
        # both succeed and leave two chosen bids / two conversations on one solid.
        solid = _lock_solid(bid.solid_id)
        bid = Bid.objects.select_for_update().select_related("bidder").get(pk=bid.id)
        # A lapsed ask is treated as expired: choosing would pull it out from under the
        # sweep, so behavior would hinge on invisible sweep timing.
        if solid.status != SolidStatus.OPEN or solid.is_lapsed or bid.status != BidStatus.PENDING:
            messages.error(request, "That bid can no longer be chosen.")
            return redirect("solid_detail", solid_id=solid.id)
        bid.status = BidStatus.CHOSEN
        bid.save(update_fields=["status", "updated_at"])
        solid.status = SolidStatus.IN_PROGRESS
        solid.chosen_bid = bid
        solid.save(update_fields=["status", "chosen_bid", "updated_at"])
        # Messaging unlocks here: one thread per chosen bid (participants denormalized).
        convo = Conversation.objects.create(
            bid=bid, solid=solid, asker=solid.asker, helper=bid.bidder
        )
        notify(
            bid.bidder, NotificationType.BID_CHOSEN,
            actor=request.user, solid=solid, bid=bid, conversation=convo,
        )
    messages.success(request, f"You chose {bid.bidder.name}. Time to arrange the details.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def resolve_solid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can resolve this solid.")

    form = ResolveForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the actual hours spent as a whole number (1 or more).")
        return redirect("solid_detail", solid_id=solid.id)

    now = timezone.now()
    with transaction.atomic():
        solid = _lock_solid(solid.id)
        if solid.status != SolidStatus.IN_PROGRESS:
            messages.error(request, "Only an in-progress solid can be resolved.")
            return redirect("solid_detail", solid_id=solid.id)
        solid.status = SolidStatus.RESOLVED
        solid.actual_hours = form.cleaned_data["actual_hours"]
        solid.resolved_at = now
        solid.save(update_fields=["status", "actual_hours", "resolved_at", "updated_at"])
        # Chosen bid is fulfilled; other still-pending bids close as resolved-by-another.
        Bid.objects.filter(pk=solid.chosen_bid_id).update(
            status=BidStatus.FULFILLED, updated_at=now
        )
        solid.bids.filter(status=BidStatus.PENDING).update(
            status=BidStatus.ASK_RESOLVED_BY_ANOTHER, updated_at=now
        )
        # Winning thread stays readable through the grace window; the sweep archives it later.
        Conversation.objects.filter(bid_id=solid.chosen_bid_id).update(
            grace_until=now + timedelta(days=CONVERSATION_GRACE_DAYS)
        )
        notify(
            solid.chosen_bid.bidder, NotificationType.SOLID_FULFILLED,
            actor=request.user, solid=solid, bid=solid.chosen_bid,
        )
    messages.success(
        request, f"Marked resolved — {solid.actual_hours}h. Thanks for closing the loop."
    )
    return redirect("solid_detail", solid_id=solid.id)


def _archive_conversation(bid_id, when):
    Conversation.objects.filter(bid_id=bid_id, archived_at__isnull=True).update(archived_at=when)


# --- State transitions & locking -------------------------------------------------
#
# Every transition runs inside a transaction that first row-locks the solid (then, where
# relevant, the bid) and re-checks state under the lock, so concurrent requests serialize
# instead of both acting on a stale read. Lock order is always solid → bid (→ conversation),
# and multi-row cascades walk rows in primary-key order, to keep deadlocks out.

LIVE_BID_STATUSES = (BidStatus.PENDING, BidStatus.CHOSEN)
LIVE_SOLID_STATUSES = (SolidStatus.OPEN, SolidStatus.IN_PROGRESS)


def _lock_solid(solid_id):
    """Fetch and row-lock a solid. Must be called inside a transaction."""
    return Solid.objects.select_for_update().get(pk=solid_id)


def _apply_withdraw_solid(solid, now, reason=WithdrawnReason.ASKER):
    """Withdraw an open/in_progress solid. `reason` records provenance (asker vs a
    moderator takedown). Locks the solid and re-checks it's still live; returns the locked,
    withdrawn solid, or None if it had already reached a terminal state. Caller owns the
    transaction. Shared by the withdraw view, account deactivation, and admin moderation."""
    solid = _lock_solid(solid.pk)
    if solid.status not in LIVE_SOLID_STATUSES:
        return None
    if solid.chosen_bid_id:
        _archive_conversation(solid.chosen_bid_id, now)
    # Every non-terminal bid closes as ask_withdrawn (the bidder's own view of "the ask
    # went away" is the same however the ask was withdrawn; provenance lives on `reason`).
    solid.bids.filter(status__in=LIVE_BID_STATUSES).update(
        status=BidStatus.ASK_WITHDRAWN, updated_at=now
    )
    solid.status = SolidStatus.WITHDRAWN
    solid.withdrawn_at = now
    solid.withdrawn_reason = reason
    solid.save(update_fields=["status", "withdrawn_at", "withdrawn_reason", "updated_at"])
    return solid


def _apply_withdraw_bid(bid, now, status=BidStatus.WITHDRAWN_BY_BIDDER):
    """End a non-terminal bid with `status` — a bidder backing out, a moderator takedown,
    or a block severing it. If it was the chosen bid, the solid falls back to open and its
    conversation is archived. Locks the solid then the bid and re-checks the bid is still
    live. Returns `(applied, was_chosen)`; `applied` is False if the bid had already ended.
    Caller owns the transaction."""
    solid = _lock_solid(bid.solid_id)
    bid = Bid.objects.select_for_update().get(pk=bid.pk)
    if bid.status not in LIVE_BID_STATUSES:
        return False, False
    was_chosen = solid.chosen_bid_id == bid.id
    bid.status = status
    bid.save(update_fields=["status", "updated_at"])
    if was_chosen:
        _archive_conversation(bid.id, now)
        solid.status = SolidStatus.OPEN
        solid.chosen_bid = None
        solid.save(update_fields=["status", "chosen_bid", "updated_at"])
    return True, was_chosen


def _apply_block_cascade(blocker, blocked, now):
    """Sever EVERY live arrangement between the pair, in both roles — a pair may hold
    several live threads at once, and a block ends all of them. Each non-terminal bid's
    terminal status is keyed to the blocker's role in THAT bid: blocker-as-asker →
    canceled_by_asker; blocker-as-bidder → withdrawn_by_bidder. A chosen bid also drops its
    solid back to open and archives its thread (like a fall-through / bidder-bail). Caller
    owns the transaction. (A bid is only ever between a solid's asker and its bidder, so
    these two querysets cover every bid between the two users.)"""
    severed = [
        (bid, BidStatus.CANCELED_BY_ASKER)
        for bid in Bid.objects.filter(
            solid__asker=blocker, bidder=blocked, status__in=LIVE_BID_STATUSES
        )
    ] + [
        (bid, BidStatus.WITHDRAWN_BY_BIDDER)
        for bid in Bid.objects.filter(
            bidder=blocker, solid__asker=blocked, status__in=LIVE_BID_STATUSES
        )
    ]
    for bid, status in sorted(severed, key=lambda pair: pair[0].solid_id):
        _apply_withdraw_bid(bid, now, status=status)


def deactivate_user(user, now, by_admin=False):
    """Soft-delete a user with the full cascade: withdraw their open/in_progress asks,
    retract their non-terminal bids, revoke every session (kick all devices), then mark
    inactive. `by_admin` distinguishes a moderator suspension (their asks → `moderator`,
    their bids → `removed_by_admin`) from voluntary self-deactivation (`asker` /
    `withdrawn_by_bidder`). Caller owns the transaction."""
    solid_reason = WithdrawnReason.MODERATOR if by_admin else WithdrawnReason.ASKER
    bid_status = BidStatus.REMOVED_BY_ADMIN if by_admin else BidStatus.WITHDRAWN_BY_BIDDER
    for solid in user.solids.filter(status__in=LIVE_SOLID_STATUSES).order_by("pk"):
        _apply_withdraw_solid(solid, now, reason=solid_reason)
    for bid in user.bids.filter(status__in=LIVE_BID_STATUSES).order_by("solid_id"):
        _apply_withdraw_bid(bid, now, status=bid_status)
    Session.objects.filter(user=user).delete()  # is_active=False only blocks re-login
    user.is_active = False
    user.deactivated_at = now
    user.save(update_fields=["is_active", "deactivated_at", "updated_at"])


def reactivate_user(user, now):
    """Reverse a suspension: re-enable login and clear the deactivation timestamp, keeping
    the invariant `deactivated_at IS NOT NULL` ⟺ `is_active = False`. This restores the
    account going forward only — the cascade run at suspension moved their asks/bids to
    terminal states, which stay terminal (a withdrawn/retracted item never reopens). The
    user returns to a cleaned-out slate. Row update only — caller owns the transaction."""
    user.is_active = True
    user.deactivated_at = None
    user.save(update_fields=["is_active", "deactivated_at", "updated_at"])


@login_required
@require_POST
def withdraw_solid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can withdraw this solid.")

    with transaction.atomic():
        withdrawn = _apply_withdraw_solid(solid, timezone.now())
        if withdrawn is None:
            messages.error(request, "This solid can no longer be withdrawn.")
            return redirect("solid_detail", solid_id=solid.id)
        # Only the chosen bidder (mid-arrangement) is notified; pending bidders stay silent.
        if withdrawn.chosen_bid_id:
            notify(
                withdrawn.chosen_bid.bidder, NotificationType.ASK_WITHDRAWN,
                actor=request.user, solid=withdrawn, bid=withdrawn.chosen_bid,
            )
    messages.success(request, "Solid withdrawn.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def reopen_solid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can reopen this solid.")

    now = timezone.now()
    with transaction.atomic():
        solid = _lock_solid(solid.id)
        if solid.status != SolidStatus.IN_PROGRESS:
            messages.error(request, "Only an in-progress solid can be sent back to open.")
            return redirect("solid_detail", solid_id=solid.id)
        chosen_bid_id = solid.chosen_bid_id
        released_bid = solid.chosen_bid  # capture before we null it, for the notification
        # The released bidder is done (terminal); other pending bids stay in play.
        Bid.objects.filter(pk=chosen_bid_id).update(
            status=BidStatus.CANCELED_BY_ASKER, updated_at=now
        )
        _archive_conversation(chosen_bid_id, now)
        solid.status = SolidStatus.OPEN
        solid.chosen_bid = None
        solid.save(update_fields=["status", "chosen_bid", "updated_at"])
        notify(
            released_bid.bidder, NotificationType.ASK_REOPENED,
            actor=request.user, solid=solid, bid=released_bid,
        )
    messages.success(request, "Sent back to open — your other bids are still in play.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def extend_solid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can extend this solid.")

    with transaction.atomic():
        solid = _lock_solid(solid.id)  # serializes against the expiry sweep
        # Extend applies before the ask lapses; once past expiry it can only be withdrawn.
        if solid.status != SolidStatus.OPEN or solid.is_lapsed:
            messages.error(request, "This ask can no longer be extended.")
            return redirect("solid_detail", solid_id=solid.id)
        solid.expires_at = timezone.now() + timedelta(days=SOLID_DEFAULT_EXPIRY_DAYS)
        solid.save(update_fields=["expires_at", "updated_at"])
    messages.success(request, f"Extended — open until {solid.expires_at:%b %-d, %Y}.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def withdraw_bid(request, bid_id):
    bid = get_object_or_404(Bid.objects.select_related("solid"), pk=bid_id)
    if bid.bidder_id != request.user.id:
        return HttpResponseForbidden("You can only withdraw your own bid.")

    with transaction.atomic():
        applied, was_chosen = _apply_withdraw_bid(bid, timezone.now())
        if not applied:
            messages.error(request, "This bid can no longer be withdrawn.")
            return redirect("solid_detail", solid_id=bid.solid_id)
        # Only a *chosen* bid backing out affects the asker (their in-progress solid
        # reopens); a pending bid quietly withdrawing doesn't notify anyone.
        if was_chosen:
            notify(
                bid.solid.asker, NotificationType.BID_WITHDRAWN,
                actor=request.user, solid=bid.solid, bid=bid,
            )
    messages.success(request, "Bid withdrawn.")
    return redirect("solid_detail", solid_id=bid.solid_id)


@login_required
def notifications_unread_count(request):
    """Lightweight JSON for the nav-bell poll — a single partial-indexed COUNT so the badge
    goes live without a full page load. Mirrors the context processor's count."""
    count = Notification.objects.filter(
        recipient=request.user, read_at__isnull=True
    ).count()
    return JsonResponse({"count": count})


@login_required
def notifications(request):
    """The full notifications list (nav-badge target). Rendering it marks everything read
    — visiting the page is the acknowledgement — so the badge clears on the next load. The
    rows shown reflect the just-cleared state (we snapshot unread ids before the update so
    the page can still dot the ones that were new)."""
    qs = (
        Notification.objects.filter(recipient=request.user)
        .select_related("actor", "solid", "conversation")
    )
    rows = list(qs[:NOTIFICATIONS_PAGE_SIZE])
    unread_ids = {n.id for n in rows if n.read_at is None}
    if unread_ids:
        Notification.objects.filter(
            recipient=request.user, read_at__isnull=True
        ).update(read_at=timezone.now())
    return render(
        request, "notifications.html", {"notifications": rows, "unread_ids": unread_ids}
    )


@login_required
def inbox(request):
    convos = (
        Conversation.objects.filter(Q(asker=request.user) | Q(helper=request.user))
        .select_related("solid", "asker", "helper")
        .order_by(F("last_message_at").desc(nulls_last=True))
    )
    threads = [
        {
            "convo": c,
            "other": c.other_party(request.user),
            "unread": c.unread_for(request.user),
        }
        for c in convos
    ]
    return render(request, "inbox.html", {"threads": threads})


def _read_field(convo, user):
    return "asker_last_read_at" if user.id == convo.asker_id else "helper_last_read_at"


def _precise_location_message(solid):
    """The asker-shareable exact start location as plain text, or None if there's nothing
    precise to share (a remote solid, or no point set). Carries the coarse label for
    context, the asker's precise note if any, and an OpenStreetMap link to the exact point
    (the point is stored as coordinates — no street-address text is kept)."""
    if solid.location_mode == LocationMode.REMOTE or solid.location_point is None:
        return None
    lat, lon = solid.location_point.y, solid.location_point.x
    lines = [f"📍 Start location: {solid.location_label}"]
    if solid.location_precise_note:
        lines.append(solid.location_precise_note)
    lines.append(f"Map: https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=18/{lat}/{lon}")
    return "\n".join(lines)


def _serialize_message(message, user):
    return {
        "id": str(message.id),
        "sender": message.sender.name,
        "mine": message.sender_id == user.id,
        "body": message.body,
        "created_at": message.created_at.isoformat(),  # cursor for the next poll
        "display_time": timezone.localtime(message.created_at).strftime("%b %-d, %H:%M"),
    }


@login_required
def conversation_detail(request, conversation_id):
    convo = get_object_or_404(
        Conversation.objects.select_related("solid", "asker", "helper"), pk=conversation_id
    )
    if not convo.is_participant(request.user):
        raise Http404  # don't leak existence to non-participants
    thread_messages = list(convo.messages.select_related("sender").all())

    # Advance this participant's read marker (server-rendered stand-in for POST /read).
    Conversation.objects.filter(pk=convo.id).update(
        **{_read_field(convo, request.user): timezone.now()}
    )

    cursor = thread_messages[-1].created_at.isoformat() if thread_messages else ""
    is_asker = request.user.id == convo.asker_id
    # Only the asker gets the copy/share affordance for their own precise start location.
    share_location_text = _precise_location_message(convo.solid) if is_asker else None
    return render(
        request,
        "conversation.html",
        {
            "convo": convo,
            "other": convo.other_party(request.user),
            "thread_messages": thread_messages,
            "writable": convo.is_writable(),
            "cursor": cursor,
            "is_asker": is_asker,
            "share_location_text": share_location_text,
        },
    )


@login_required
def messages_feed(request, conversation_id):
    """JSON of messages newer than ?after=<iso>. Polled by the thread page for live updates."""
    convo = get_object_or_404(
        Conversation.objects.select_related("asker", "helper"), pk=conversation_id
    )
    if not convo.is_participant(request.user):
        raise Http404

    qs = convo.messages.select_related("sender").all()
    after = request.GET.get("after")
    if after:
        dt = parse_datetime(after)
        if dt is not None:
            qs = qs.filter(created_at__gt=dt)
    new_messages = list(qs)

    # Seeing new messages advances the reader's marker; skip the write when nothing is new.
    if new_messages:
        Conversation.objects.filter(pk=convo.id).update(
            **{_read_field(convo, request.user): timezone.now()}
        )
    return JsonResponse(
        {
            "messages": [_serialize_message(m, request.user) for m in new_messages],
            "writable": convo.is_writable(),
        }
    )


@login_required
@require_POST
def post_message(request, conversation_id):
    convo = get_object_or_404(Conversation, pk=conversation_id)
    wants_json = request.headers.get("x-requested-with") == "XMLHttpRequest"

    if not convo.is_participant(request.user):
        raise Http404

    body = request.POST.get("body", "").strip()
    if not body:
        if wants_json:
            return JsonResponse({"error": "empty"}, status=400)
        messages.error(request, "Message can't be empty.")
        return redirect("conversation", conversation_id=convo.id)

    now = timezone.now()
    with transaction.atomic():
        # Lock the thread and re-check writability, so a message can't slip in after a
        # concurrent archive (reopen / withdraw / block) has closed it.
        convo = Conversation.objects.select_for_update().get(pk=convo.id)
        if not convo.is_writable():
            if wants_json:
                return JsonResponse({"error": "read_only"}, status=409)
            messages.error(request, "This conversation is read-only.")
            return redirect("conversation", conversation_id=convo.id)
        message = Message.objects.create(conversation=convo, sender=request.user, body=body)
        # Bump the inbox sort key; the sender has by definition read up to their own message.
        Conversation.objects.filter(pk=convo.id).update(
            last_message_at=now, **{_read_field(convo, request.user): now}
        )
    if wants_json:
        return JsonResponse({"message": _serialize_message(message, request.user)})
    return redirect("conversation", conversation_id=convo.id)


@login_required
@require_POST
def share_location(request, conversation_id):
    """The asker posts their solid's exact start location into the thread — the deliberate
    reveal to the chosen helper, on the asker's terms. Asker-only; the helper never has this
    affordance (and doesn't see the precise spot until this message arrives)."""
    convo = get_object_or_404(Conversation.objects.select_related("solid"), pk=conversation_id)
    if request.user.id != convo.asker_id:
        return HttpResponseForbidden("Only the asker can share the start location.")

    body = _precise_location_message(convo.solid)
    if body is None:
        messages.error(request, "This solid has no start location to share.")
        return redirect("conversation", conversation_id=convo.id)

    now = timezone.now()
    with transaction.atomic():
        # Same lock + re-check as post_message: never reveal into a just-archived thread.
        convo = Conversation.objects.select_for_update().get(pk=convo.id)
        if not convo.is_writable():
            messages.error(request, "This conversation is read-only.")
            return redirect("conversation", conversation_id=convo.id)
        Message.objects.create(conversation=convo, sender=request.user, body=body)
        Conversation.objects.filter(pk=convo.id).update(
            last_message_at=now, asker_last_read_at=now
        )
    messages.success(request, "Start location shared in the conversation.")
    return redirect("conversation", conversation_id=convo.id)


# --- Safety: blocks & reports ------------------------------------------------


@login_required
@require_POST
def block_user(request, user_id):
    person = get_object_or_404(User, pk=user_id, is_active=True)
    if person.id == request.user.id:
        return HttpResponseForbidden("You can't block yourself.")
    with transaction.atomic():
        _, created = UserBlock.objects.get_or_create(blocker=request.user, blocked=person)
        if created:  # first block → sever every live arrangement between the pair
            _apply_block_cascade(request.user, person, timezone.now())
    messages.success(
        request, f"You've blocked {person.name}. They can no longer see or contact you."
    )
    return redirect("profile", user_id=person.id)


@login_required
@require_POST
def unblock_user(request, user_id):
    # No is_active filter: a deactivated user can still be unblocked. Restores visibility
    # going forward only — severed arrangements stay terminal.
    person = get_object_or_404(User, pk=user_id)
    UserBlock.objects.filter(blocker=request.user, blocked=person).delete()
    messages.success(request, f"You've unblocked {person.name}.")
    return redirect("profile", user_id=person.id)


@login_required
def blocks(request):
    rows = (
        UserBlock.objects.filter(blocker=request.user)
        .select_related("blocked")
        .order_by("-created_at")
    )
    return render(request, "blocks.html", {"blocks": rows})


def _already_reported(user, reported_user, context_fk):
    """True if `user` has an open (unhandled) report against the same target — the same
    artifact, or the same person when there's no artifact. Blocks duplicate filings; a
    handled report doesn't count, so the same thing can be re-reported if it recurs."""
    qs = Report.objects.filter(
        reporter=user, reported_user=reported_user, handled_at__isnull=True
    )
    if context_fk:
        qs = qs.filter(**context_fk)
    else:
        qs = qs.filter(solid__isnull=True, bid__isnull=True, message__isnull=True)
    return qs.exists()


def _handle_report(request, *, reported_user, context_label, back_url, **context_fk):
    """Render/handle the report form for a subject user + optional context artifact.
    `context_fk` is at most one of solid=/bid=/message= set from the reported object."""
    if reported_user.id == request.user.id:
        return HttpResponseForbidden("You can't report yourself.")
    if _already_reported(request.user, reported_user, context_fk):
        messages.info(request, "You've already reported this — our team is reviewing it.")
        return redirect(back_url)
    if request.method == "POST":
        form = ReportForm(request.POST)
        if form.is_valid():
            report = form.save(commit=False)
            report.reporter = request.user
            report.reported_user = reported_user
            for field, obj in context_fk.items():
                setattr(report, field, obj)
            report.save()
            # Confirmation offers a follow-up block (report ≠ block; we keep them
            # distinct but let the reporter act on both together).
            already_blocked = UserBlock.objects.filter(
                blocker=request.user, blocked=reported_user
            ).exists()
            return render(
                request,
                "report_done.html",
                {
                    "reported_user": reported_user,
                    "back_url": back_url,
                    "offer_block": reported_user.is_active and not already_blocked,
                },
            )
    else:
        form = ReportForm()
    return render(
        request,
        "report.html",
        {
            "form": form,
            "reported_user": reported_user,
            "context_label": context_label,
            "back_url": back_url,
        },
    )


@login_required
def report_user(request, user_id):
    person = get_object_or_404(User, pk=user_id, is_active=True)
    return _handle_report(
        request,
        reported_user=person,
        context_label=person.name,
        back_url=reverse("profile", args=[person.id]),
    )


@login_required
def report_solid(request, solid_id):
    solid = get_object_or_404(Solid.objects.select_related("asker"), pk=solid_id)
    if solid.asker_id in _walled_user_ids(request.user):
        raise Http404  # can't report a solid you can't see
    return _handle_report(
        request,
        reported_user=solid.asker,
        solid=solid,
        context_label=f"this ask — “{solid.description[:60]}”",
        back_url=reverse("solid_detail", args=[solid.id]),
    )


@login_required
def report_bid(request, bid_id):
    bid = get_object_or_404(Bid.objects.select_related("solid", "bidder"), pk=bid_id)
    if bid.solid.asker_id != request.user.id:
        raise Http404  # bids are visible only to their solid's asker
    return _handle_report(
        request,
        reported_user=bid.bidder,
        bid=bid,
        context_label=f"{bid.bidder.name}'s bid",
        back_url=reverse("solid_detail", args=[bid.solid_id]),
    )


@login_required
def report_message(request, message_id):
    message = get_object_or_404(
        Message.objects.select_related("sender", "conversation"), pk=message_id
    )
    if not message.conversation.is_participant(request.user):
        raise Http404  # only participants can see (or report) a message
    return _handle_report(
        request,
        reported_user=message.sender,
        message=message,
        context_label="this message",
        back_url=reverse("conversation", args=[message.conversation_id]),
    )
