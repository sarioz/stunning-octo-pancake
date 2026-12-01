import uuid
from datetime import timedelta

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.contrib.gis.db import models
from django.contrib.postgres.indexes import GistIndex
from django.contrib.sessions.base_session import AbstractBaseSession
from django.core.validators import MinValueValidator
from django.urls import reverse
from django.utils import timezone

# Policy constants (mirror the const_* SQL functions in design/data-model.md).
SOLID_DEFAULT_EXPIRY_DAYS = 30
# How close to expires_at an open ask must be before the owner can extend it (and
# sees an "expiring soon" nudge). Before this window there's nothing to act on.
SOLID_EXTEND_WINDOW_DAYS = 7
CONVERSATION_GRACE_DAYS = 2


# Username policy: the private sign-in handle. Lowercase ASCII letters and digits only (so
# never an "@"), length bounded by these constants. Enforced by the form for friendly errors
# and by a DB CHECK constraint (see User.Meta) as the backstop.
USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 30
USERNAME_PATTERN = rf"^[a-z0-9]{{{USERNAME_MIN_LENGTH},{USERNAME_MAX_LENGTH}}}$"


def default_solid_expiry():
    return timezone.now() + timedelta(days=SOLID_DEFAULT_EXPIRY_DAYS)


class PlaceGranularity(models.TextChoices):
    NEIGHBORHOOD = "neighborhood", "Neighborhood"
    LOCALITY = "locality", "Locality"
    REGION = "region", "Region"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, username, password, **extra):
        if not username:
            raise ValueError("Username is required")
        email = extra.pop("email", None)
        if email:  # optional; `email` holds only a verified address (see User.email)
            extra["email"] = self.normalize_email(email).lower()
            extra.setdefault("email_verified_at", timezone.now())
        user = self.model(username=username.lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def get_by_natural_key(self, username):
        # Sign-in is case-insensitive: stored usernames are lowercase, so lowercase the input.
        return self.get(**{self.model.USERNAME_FIELD: username.lower()})

    def create_user(self, username, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(username, password, **extra)

    def create_superuser(self, username, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        # Required non-null fields need sensible defaults for `createsuperuser`.
        extra.setdefault("name", "Admin")
        extra.setdefault("birth_year", 1970)
        extra.setdefault("adult_verified_at", timezone.now())
        extra.setdefault("no_money_agreed_at", timezone.now())
        if extra["is_staff"] is not True or extra["is_superuser"] is not True:
            raise ValueError("Superuser must have is_staff=True and is_superuser=True")
        return self._create_user(username, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom user. Signs in with a private, immutable username (lowercase letters + digits);
    email is optional (added later, not at signup). DOB minimized to birth_year +
    adult_verified_at."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # PRIVATE sign-in handle — never shown to other members (they see name + location).
    username = models.CharField(max_length=USERNAME_MAX_LENGTH, unique=True)
    name = models.CharField(max_length=120)  # display name, shown to others
    # The VERIFIED address only (NULL = none), so UNIQUE here means "one verified email per
    # account" (Postgres UNIQUE ignores NULLs). An address awaiting confirmation lives in
    # pending_email, which isn't unique: an unconfirmed claim blocks no one. See design/email.md.
    email = models.EmailField(unique=True, null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    pending_email = models.EmailField(null=True, blank=True)
    # Last send of each kind, for the per-user cooldowns (core.emails); stored on the row so
    # they hold across gunicorn workers without a shared cache.
    pending_email_sent_at = models.DateTimeField(null=True, blank=True)
    password_reset_sent_at = models.DateTimeField(null=True, blank=True)


    # Location: PRIVATE precise point (matching) vs PUBLIC coarse label (display)
    home_point = models.PointField(geography=True, null=True, blank=True)  # PRIVATE
    home_place_name = models.CharField(max_length=200, null=True, blank=True)  # PRIVATE
    home_granularity = models.CharField(
        max_length=20, choices=PlaceGranularity, null=True, blank=True
    )
    home_label = models.CharField(max_length=200, null=True, blank=True)  # PUBLIC coarse

    # Prerequisites of use (DOB validated at signup, then minimized).
    birth_year = models.SmallIntegerField()
    adult_verified_at = models.DateTimeField()
    no_money_agreed_at = models.DateTimeField()

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["name"]

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(username__regex=USERNAME_PATTERN),
                name="username_lowercase_alnum",
            ),
        ]

    def save(self, *args, **kwargs):
        # Addresses are compared case-insensitively: store them lowercased on every path
        # (signup, the email flow, Django admin edits). No other normalization (design/email.md).
        if self.email:
            self.email = self.email.strip().lower()
            # `email` is the verified address by definition: one set directly (an admin edit,
            # createsuperuser) counts as verified now.
            if self.email_verified_at is None:
                self.email_verified_at = timezone.now()
        if self.pending_email:
            self.pending_email = self.pending_email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def initials(self):
        # Avatar initials from the display name: first + last word, else first char.
        parts = self.name.split()
        if not parts:
            return "?"
        if len(parts) == 1:
            return parts[0][0].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    def __str__(self):
        return f"{self.name} ({self.username})"


class SolidStatus(models.TextChoices):
    OPEN = "open", "Open"
    IN_PROGRESS = "in_progress", "In progress"
    RESOLVED = "resolved", "Resolved"
    WITHDRAWN = "withdrawn", "Withdrawn"


class LocationMode(models.TextChoices):
    # Order = the dropdown order (most in-person → least). "Preferred in-person" means remote
    # is acceptable too, so the feed treats preferred as remote-eligible (see core.views.feed).
    REQUIRED = "required", "Required in-person"
    PREFERRED = "preferred", "Preferred in-person"
    REMOTE = "remote", "Remote only"


class WithdrawnReason(models.TextChoices):
    ASKER = "asker", "Withdrawn by asker"  # deliberate
    EXPIRED = "expired", "Expired"  # auto-withdrawn past expires_at (sweep, later)
    MODERATOR = "moderator", "Removed by a moderator"  # admin takedown


class Solid(models.Model):
    """An ask. Location (when present) is the favor's STARTING point."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asker = models.ForeignKey(User, on_delete=models.PROTECT, related_name="solids")
    description = models.TextField()
    # Optional rough estimate in whole person-hours (≥ 1); fractional precision is noise here.
    size_hours = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)]
    )

    location_mode = models.CharField(
        max_length=12, choices=LocationMode, default=LocationMode.REMOTE
    )
    # Proximity search only ever touches open solids, so the spatial index is
    # partial (see Meta.indexes) rather than the default full GiST on every row.
    location_point = models.PointField(
        geography=True, null=True, blank=True, spatial_index=False
    )  # PRIVATE (start)
    location_label = models.CharField(max_length=200, null=True, blank=True)  # PUBLIC coarse
    location_granularity = models.CharField(
        max_length=20, choices=PlaceGranularity, null=True, blank=True
    )
    location_precise_note = models.TextField(null=True, blank=True)  # PRIVATE

    expires_at = models.DateTimeField(default=default_solid_expiry, null=True, blank=True)
    status = models.CharField(max_length=12, choices=SolidStatus, default=SolidStatus.OPEN)
    # Set when in_progress; cleared on fall-through. Benign cycle with bids.solid (nullable FK).
    chosen_bid = models.ForeignKey(
        "Bid", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Whole person-hours (≥ 1), recorded by the asker immediately before resolving.
    actual_hours = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)]
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_reason = models.CharField(
        max_length=12, choices=WithdrawnReason, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Actual hours are required exactly at resolution (mirrors the DDL CHECK).
            models.CheckConstraint(
                condition=~models.Q(status=SolidStatus.RESOLVED)
                | models.Q(actual_hours__isnull=False),
                name="resolved_requires_hours",
            ),
            models.CheckConstraint(
                condition=models.Q(size_hours__isnull=True) | models.Q(size_hours__gte=1),
                name="size_hours_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_hours__isnull=True) | models.Q(actual_hours__gte=1),
                name="actual_hours_positive",
            ),
        ]
        indexes = [
            # Proximity search runs only over open solids; a partial GiST index
            # keeps it small and fast (mirrors data-model.md's search strategy).
            GistIndex(
                fields=["location_point"],
                condition=models.Q(status=SolidStatus.OPEN),
                name="solids_open_location_gix",
            ),
        ]

    @property
    def status_pill(self):
        # CSS pill modifier for this status (the in_progress value maps to `.pill.progress`).
        return "progress" if self.status == SolidStatus.IN_PROGRESS else self.status

    @property
    def expires_soon(self):
        """Open and inside the extend window (not yet lapsed): show Extend + a nudge."""
        if self.status != SolidStatus.OPEN or self.expires_at is None:
            return False
        now = timezone.now()
        return now < self.expires_at <= now + timedelta(days=SOLID_EXTEND_WINDOW_DAYS)

    @property
    def is_lapsed(self):
        """Open but past expires_at — off the feed, awaiting the sweep. Treated as expired."""
        return (
            self.status == SolidStatus.OPEN
            and self.expires_at is not None
            and self.expires_at <= timezone.now()
        )

    @property
    def is_admin_removed(self):
        """Withdrawn via a moderator takedown (vs the asker's own withdrawal or expiry)."""
        return (
            self.status == SolidStatus.WITHDRAWN
            and self.withdrawn_reason == WithdrawnReason.MODERATOR
        )

    @property
    def display_description(self):
        """User-facing description — suppressed to a neutral stub once a moderator removes
        the ask (the "by a moderator" provenance is shown to the owner separately, so the
        stub itself doesn't advertise moderation). Original stays in the row for admin/audit."""
        return "This ask was removed." if self.is_admin_removed else self.description

    def __str__(self):
        return self.description[:60]


class BidStatus(models.TextChoices):
    # Active
    PENDING = "pending", "Pending"
    CHOSEN = "chosen", "Chosen"
    # Terminal
    FULFILLED = "fulfilled", "Fulfilled"  # happy path: solid resolved with this bid
    WITHDRAWN_BY_BIDDER = "withdrawn_by_bidder", "Withdrawn by bidder"
    CANCELED_BY_ASKER = "canceled_by_asker", "Canceled by asker"  # fall-through release
    ASK_WITHDRAWN = "ask_withdrawn", "Ask withdrawn"
    ASK_RESOLVED_BY_ANOTHER = "ask_resolved_by_another", "Ask resolved by another"
    REMOVED_BY_ADMIN = "removed_by_admin", "Removed by a moderator"  # direct admin retraction


class Bid(models.Model):
    """Willingness to fulfill an open solid. One row per (solid, bidder), kept even
    when terminal so UNIQUE enforces no re-bidding, however the bid ended."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    solid = models.ForeignKey(Solid, on_delete=models.CASCADE, related_name="bids")
    bidder = models.ForeignKey(User, on_delete=models.PROTECT, related_name="bids")
    note = models.TextField(null=True, blank=True)  # optional; a bid may have an empty note
    status = models.CharField(max_length=24, choices=BidStatus, default=BidStatus.PENDING)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["solid", "bidder"], name="one_bid_per_user"),
        ]

    @property
    def is_admin_removed(self):
        return self.status == BidStatus.REMOVED_BY_ADMIN

    @property
    def display_note(self):
        """Bid note — suppressed once a moderator removes the bid (the note is the
        reportable content). Original stays in the row for admin/audit."""
        return None if self.is_admin_removed else self.note

    def __str__(self):
        return f"{self.bidder.name} → {self.solid.description[:40]} ({self.status})"


class Conversation(models.Model):
    """One thread per chosen bid (the messaging unlock rule). Participants are the asker
    and the chosen helper. solid/asker/helper are denormalized from the bid at creation
    and never change, so inbox/participant checks stay join-free."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bid = models.OneToOneField(Bid, on_delete=models.PROTECT, related_name="conversation")
    solid = models.ForeignKey(Solid, on_delete=models.CASCADE, related_name="conversations")
    asker = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="conversations_as_asker"
    )
    helper = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="conversations_as_helper"
    )

    opened_at = models.DateTimeField(default=timezone.now)
    grace_until = models.DateTimeField(null=True, blank=True)  # set at resolution
    archived_at = models.DateTimeField(null=True, blank=True)  # read-only once set
    last_message_at = models.DateTimeField(null=True, blank=True)  # inbox sort key
    asker_last_read_at = models.DateTimeField(null=True, blank=True)
    helper_last_read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_message_at"]

    def is_participant(self, user):
        return user.id in (self.asker_id, self.helper_id)

    def other_party(self, user):
        return self.helper if user.id == self.asker_id else self.asker

    def is_writable(self):
        # Mirrors the data-model rule: writable while not archived and within grace (if set).
        if self.archived_at is not None:
            return False
        return self.grace_until is None or timezone.now() <= self.grace_until

    def unread_for(self, user):
        if not self.last_message_at:
            return False
        last_read = (
            self.asker_last_read_at if user.id == self.asker_id else self.helper_last_read_at
        )
        return last_read is None or self.last_message_at > last_read

    def __str__(self):
        return f"{self.asker.name} ↔ {self.helper.name}"


class Message(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.ForeignKey(User, on_delete=models.PROTECT, related_name="messages_sent")
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.sender.name}: {self.body[:40]}"


class UserBlock(models.Model):
    """One user walling off another. Stored one-directionally (who initiated it) but
    enforced symmetrically (see core.views._walled_user_ids): a single row (a→b) hides
    each from the other. The *severing* of any live arrangement between the pair happens
    in the block view's cascade, not here. Silent — the blocked user is never notified."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    blocker = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocks_made")
    blocked = models.ForeignKey(User, on_delete=models.CASCADE, related_name="blocks_received")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["blocker", "blocked"], name="one_block_per_pair"),
            models.CheckConstraint(
                condition=~models.Q(blocker=models.F("blocked")), name="no_self_block"
            ),
        ]
        indexes = [models.Index(fields=["blocked"])]  # reverse "who blocked me" lookups

    def __str__(self):
        return f"{self.blocker.name} ⊘ {self.blocked.name}"


class ReportReason(models.TextChoices):
    HARASSMENT = "harassment", "Harassment or abuse"
    SPAM = "spam", "Spam"
    INAPPROPRIATE = "inappropriate", "Inappropriate content"
    # Names are real and permanent and there's no verified identity link, so passing yourself
    # off as another (real) person is a first-class violation worth its own triage bucket.
    IMPERSONATION = "impersonation", "Pretending to be someone else"
    # "No money changes hands" is a hard product constraint, so money in either direction
    # is a first-class violation, not generic "inappropriate."
    PAYMENT_ASK = "payment_solicitation", "Asking for money"
    PAYMENT_OFFER = "payment_offer", "Offering money"
    SAFETY = "safety", "Safety concern"
    OTHER = "other", "Something else"


class Report(models.Model):
    """A safety report. Always names a person (`reported_user`), optionally carrying the
    artifact that prompted it as one nullable context FK (`solid`/`bid`/`message`). No
    polymorphic target — every reference is a real FK. `reported_user` is denormalized
    (it equals the artifact's owner) so triage is join-free and the report still names its
    subject even if the artifact is later removed. Triaged via Django admin this cut."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reporter = models.ForeignKey(User, on_delete=models.PROTECT, related_name="reports_made")
    reported_user = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="reports_received"
    )
    # At most one context artifact set — the surface the report came from. SET_NULL so a
    # withdrawn solid / removed message doesn't take the report with it.
    solid = models.ForeignKey(
        Solid, on_delete=models.SET_NULL, null=True, blank=True, related_name="reports"
    )
    bid = models.ForeignKey(
        Bid, on_delete=models.SET_NULL, null=True, blank=True, related_name="reports"
    )
    message = models.ForeignKey(
        Message, on_delete=models.SET_NULL, null=True, blank=True, related_name="reports"
    )
    reason = models.CharField(max_length=24, choices=ReportReason)
    details = models.TextField(null=True, blank=True)

    handled_at = models.DateTimeField(null=True, blank=True)  # null = still open in the queue
    handled_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="reports_handled"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(reporter=models.F("reported_user")), name="no_self_report"
            ),
        ]
        indexes = [
            models.Index(fields=["reported_user"]),  # prior reports on a user
            models.Index(
                fields=["created_at"],
                condition=models.Q(handled_at__isnull=True),
                name="reports_open_idx",  # the moderation queue
            ),
        ]

    def __str__(self):
        return f"{self.reporter.name} → {self.reported_user.name} ({self.reason})"


class NotificationType(models.TextChoices):
    BID_PLACED = "bid_placed", "New bid on your ask"
    BID_CHOSEN = "bid_chosen", "Your bid was chosen"
    SOLID_FULFILLED = "solid_fulfilled", "A solid you helped with was fulfilled"
    ASK_WITHDRAWN = "ask_withdrawn", "An ask you were helping with was withdrawn"
    ASK_REOPENED = "ask_reopened", "You were released from a solid"
    BID_WITHDRAWN = "bid_withdrawn", "Your chosen helper stepped back"


# Truncation width for the ask description embedded in a notification's one-line copy.
NOTIFICATION_DESC_CHARS = 60

# Per-type copy templates, formatted with {who} (the actor's name) and {desc} (the ask
# description). Keyed by NotificationType so copy can't silently diverge from the enum: a
# new type with no entry here raises KeyError at render time, and `test_notification_copy_
# is_total` asserts the mapping covers every member. There is deliberately NO fallback
# string — a mystery "you have a notification" is worse than a caught, loud omission.
_NOTIFICATION_TEMPLATES = {
    NotificationType.BID_PLACED: "{who} offered to help with “{desc}”.",
    NotificationType.BID_CHOSEN: "{who} chose your bid on “{desc}” — time to arrange the details.",
    NotificationType.SOLID_FULFILLED: "A solid you helped with was marked fulfilled — “{desc}”. Thanks!",
    NotificationType.ASK_WITHDRAWN: "{who} withdrew “{desc}” — that arrangement is off.",
    NotificationType.ASK_REOPENED: "{who} sent “{desc}” back to open — you’re no longer the chosen helper.",
    NotificationType.BID_WITHDRAWN: "{who} stepped back from “{desc}” — it’s open for bids again.",
}

_NOTIFICATION_ICONS = {
    NotificationType.BID_PLACED: "🙋",
    NotificationType.BID_CHOSEN: "🎉",
    NotificationType.SOLID_FULFILLED: "✅",
    NotificationType.ASK_WITHDRAWN: "🚫",
    NotificationType.ASK_REOPENED: "↩️",
    NotificationType.BID_WITHDRAWN: "↩️",
}


class Notification(models.Model):
    """An in-app notification for one recipient about one domain event. Follows the Report
    pattern — a typed row with nullable context FKs, no polymorphism. Copy, icon, and the
    deep-link target are *derived* from `type` + context at render time (nothing denormalized),
    so a later edit to wording or an admin content-suppression is reflected retroactively.
    `read_at IS NULL` = unread, which drives the nav badge. Rows are derived state (like
    `sessions`): `recipient` CASCADEs, context FKs SET_NULL so a withdrawn solid / purged
    thread doesn't take the notification with it (the copy still stands; the link degrades)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="notifications"
    )
    # The other party whose action triggered this (for the "{Bidder}"/"{Asker}" in the copy).
    actor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    type = models.CharField(max_length=20, choices=NotificationType)
    solid = models.ForeignKey(
        Solid, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    bid = models.ForeignKey(
        Bid, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    conversation = models.ForeignKey(
        Conversation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["recipient", "-created_at"]),  # the list page
            models.Index(
                fields=["recipient"],
                condition=models.Q(read_at__isnull=True),
                name="notifications_unread_idx",  # the badge count
            ),
        ]

    @property
    def actor_name(self):
        return self.actor.name if self.actor else "Someone"

    @property
    def icon(self):
        return _NOTIFICATION_ICONS.get(self.type, "🔔")

    def _desc(self):
        # display_description honors admin content-suppression; fall back if the solid is gone.
        if not self.solid_id:
            return "a solid"
        text = self.solid.display_description
        if len(text) > NOTIFICATION_DESC_CHARS:
            text = text[:NOTIFICATION_DESC_CHARS].rstrip() + "…"
        return text

    @property
    def message(self):
        # KeyError here (a type with no template) is intentional — see _NOTIFICATION_TEMPLATES.
        return _NOTIFICATION_TEMPLATES[self.type].format(who=self.actor_name, desc=self._desc())

    @property
    def target_url(self):
        # Chosen-bid notice deep-links into the thread to arrange details; the rest to the ask.
        if self.type == NotificationType.BID_CHOSEN and self.conversation_id:
            return reverse("conversation", args=[self.conversation_id])
        if self.solid_id:
            return reverse("solid_detail", args=[self.solid_id])
        return reverse("notifications")

    def __str__(self):
        return f"{self.type} → {self.recipient.name}"


class GeocoderUsage(models.Model):
    """One row per UTC hour tallying live geocoder calls. Backs the rolling-window
    daily-quota guard (sum over the trailing window) and doubles as a usage log for
    capacity planning. Rows are kept indefinitely — one per hour is a trivial ~9k/year,
    and the full history is what makes trend visibility useful."""

    hour = models.DateTimeField(primary_key=True)  # UTC, truncated to the hour
    count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-hour"]

    def __str__(self):
        return f"{self.hour:%Y-%m-%d %H:00}Z × {self.count}"


class GeocoderThrottle(models.Model):
    """Singleton row holding the outbound geocoder token bucket. Kept in Postgres (not
    process memory) so every gunicorn worker and process draws from ONE bucket — per-process
    buckets would multiply the allowed rate by the worker count. Accessed only under a row
    lock by `core.geocoding.SharedTokenBucket`; live calls are rare (the response cache
    absorbs most), so the serialized lock is cheap."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    tokens = models.FloatField()
    updated_at = models.DateTimeField()

    def __str__(self):
        return f"{self.tokens:.2f} tokens @ {self.updated_at:%H:%M:%S}"


class Session(AbstractBaseSession):
    """Server-side session backing cookie auth, per the design's `sessions` table.

    Stored via the custom engine in `core.sessions`: the primary key holds a HASH of
    the cookie token (never the raw value), so a DB leak can't reconstruct live cookies.
    `expire_date` (inherited) is the sliding idle expiry; `absolute_expires_at` is the
    hard cap. Deleting a row = instant revocation (one device, or `WHERE user_id`)."""

    # Override the abstract PK to fit a sha256 hex digest (raw key lives only in the cookie).
    session_key = models.CharField(max_length=64, primary_key=True)
    user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="sessions"
    )
    persistent = models.BooleanField(default=False)  # "remember me"
    absolute_expires_at = models.DateTimeField()
    last_seen_at = models.DateTimeField(default=timezone.now)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user"])]  # expire_date is already indexed

    @classmethod
    def get_session_store_class(cls):
        from .sessions import SessionStore

        return SessionStore
