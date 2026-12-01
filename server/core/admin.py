from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone

from .models import (
    Bid,
    BidStatus,
    Notification,
    Report,
    Solid,
    SolidStatus,
    User,
    UserBlock,
    WithdrawnReason,
)


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ("username", "name", "email", "is_active", "is_staff", "created_at")
    list_filter = ("is_active", "is_staff")
    search_fields = ("username", "name", "email")
    ordering = ("-created_at",)
    actions = ("suspend_users", "reactivate_users")
    # Suspend/reactivate own is_active + deactivated_at as a pair (keeping the invariant
    # deactivated_at IS NOT NULL ⟺ is_active=False). Editing either raw column by hand
    # would break that pairing, so they're read-only on the change form — use the actions.
    # The email flow owns the pending address and the send timestamps (design/email.md); an
    # admin may still set or fix `email` itself (saved lowercased, counts as verified).
    readonly_fields = (
        "is_active",
        "deactivated_at",
        "pending_email",
        "pending_email_sent_at",
        "password_reset_sent_at",
    )

    @admin.action(description="Suspend user (withdraw their asks + retract bids, kick sessions)")
    def suspend_users(self, request, queryset):
        # Reuse the same cascade as self-service deactivation, so a moderator suspension
        # leaves nothing live dangling for counterparties.
        from .views import deactivate_user

        now = timezone.now()
        count = 0
        for user in queryset.filter(is_active=True):
            with transaction.atomic():
                deactivate_user(user, now, by_admin=True)
            count += 1
        self.message_user(request, f"Suspended {count} user(s) and cleaned up their live asks/bids.")

    @admin.action(description="Reactivate user (re-enable login; prior asks/bids stay terminal)")
    def reactivate_users(self, request, queryset):
        from .views import reactivate_user

        now = timezone.now()
        count = 0
        for user in queryset.filter(is_active=False):
            with transaction.atomic():
                reactivate_user(user, now)
            count += 1
        self.message_user(request, f"Reactivated {count} user(s). Their old asks/bids stay closed.")


@admin.register(Solid)
class SolidAdmin(admin.ModelAdmin):
    list_display = ("description", "asker", "status", "location_mode", "created_at")
    list_filter = ("status", "location_mode")
    search_fields = ("description",)
    actions = ("withdraw_solids",)

    @admin.action(description="Withdraw solid (close bids + archive thread)")
    def withdraw_solids(self, request, queryset):
        from .views import _apply_withdraw_solid

        now = timezone.now()
        count = 0
        for solid in queryset.filter(
            status__in=[SolidStatus.OPEN, SolidStatus.IN_PROGRESS]
        ).order_by("pk"):
            with transaction.atomic():
                # The helper re-checks under a row lock; count only what actually withdrew.
                if _apply_withdraw_solid(solid, now, reason=WithdrawnReason.MODERATOR):
                    count += 1
        self.message_user(request, f"Withdrew {count} solid(s).")


@admin.register(Bid)
class BidAdmin(admin.ModelAdmin):
    list_display = ("bidder", "solid", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("bidder__name", "solid__description")
    actions = ("withdraw_bids",)

    @admin.action(description="Retract bid (release the solid to open if it was chosen)")
    def withdraw_bids(self, request, queryset):
        from .views import _apply_withdraw_bid

        now = timezone.now()
        count = 0
        for bid in queryset.filter(
            status__in=[BidStatus.PENDING, BidStatus.CHOSEN]
        ).order_by("solid_id"):
            with transaction.atomic():
                applied, _ = _apply_withdraw_bid(bid, now, status=BidStatus.REMOVED_BY_ADMIN)
            count += applied
        self.message_user(request, f"Retracted {count} bid(s).")


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("created_at", "reason", "reported_user", "reporter", "context", "handled_at")
    list_filter = ("reason", ("handled_at", admin.EmptyFieldListFilter))  # unhandled = the queue
    search_fields = ("reported_user__name", "reporter__name", "details")
    raw_id_fields = ("reporter", "reported_user", "solid", "bid", "message", "handled_by")
    readonly_fields = ("created_at",)
    actions = ("mark_handled",)
    # Adds the object-level moderation buttons (withdraw ask / retract bid / suspend / handle).
    change_form_template = "admin/core/report/change_form.html"

    @admin.display(description="Context")
    def context(self, obj):
        if obj.solid_id:
            return f"solid: {obj.solid}"
        if obj.bid_id:
            return f"bid: {obj.bid}"
        if obj.message_id:
            return f"message: {obj.message}"
        return "—"

    @admin.action(description="Mark selected reports handled")
    def mark_handled(self, request, queryset):
        queryset.filter(handled_at__isnull=True).update(
            handled_at=timezone.now(), handled_by=request.user
        )

    # --- Object-level moderation actions (buttons on the report change page) ----------

    def get_urls(self):
        mine = [
            path(
                "<uuid:object_id>/withdraw-solid/",
                self.admin_site.admin_view(self.withdraw_solid_view),
                name="core_report_withdraw_solid",
            ),
            path(
                "<uuid:object_id>/retract-bid/",
                self.admin_site.admin_view(self.retract_bid_view),
                name="core_report_retract_bid",
            ),
            path(
                "<uuid:object_id>/suspend-user/",
                self.admin_site.admin_view(self.suspend_user_view),
                name="core_report_suspend_user",
            ),
            path(
                "<uuid:object_id>/reactivate-user/",
                self.admin_site.admin_view(self.reactivate_user_view),
                name="core_report_reactivate_user",
            ),
            path(
                "<uuid:object_id>/mark-handled/",
                self.admin_site.admin_view(self.mark_handled_view),
                name="core_report_mark_handled",
            ),
        ]
        return mine + super().get_urls()

    def _report_for_action(self, request, object_id):
        """Fetch the report for a POSTed action, or None to bounce back to the page."""
        if request.method != "POST":
            return None
        report = self.get_object(request, object_id)
        if report is None or not self.has_change_permission(request, report):
            raise PermissionDenied
        return report

    def _back(self, object_id):
        return redirect(reverse("admin:core_report_change", args=[object_id]))

    def change_view(self, request, object_id, form_url="", extra_context=None):
        # Expose what's actionable so the template can show only the live buttons.
        extra_context = extra_context or {}
        report = self.get_object(request, object_id)
        if report is not None:
            extra_context.update(
                {
                    "has_solid": bool(report.solid_id),
                    "solid_status_display": report.solid.get_status_display() if report.solid_id else "",
                    "can_withdraw_solid": bool(report.solid_id)
                    and report.solid.status in (SolidStatus.OPEN, SolidStatus.IN_PROGRESS),
                    "has_bid": bool(report.bid_id),
                    "bid_status_display": report.bid.get_status_display() if report.bid_id else "",
                    "can_retract_bid": bool(report.bid_id)
                    and report.bid.status in (BidStatus.PENDING, BidStatus.CHOSEN),
                    "can_suspend_user": report.reported_user.is_active,
                    "can_reactivate_user": not report.reported_user.is_active,
                    "can_mark_handled": report.handled_at is None,
                }
            )
        return super().change_view(request, object_id, form_url, extra_context=extra_context)

    def withdraw_solid_view(self, request, object_id):
        report = self._report_for_action(request, object_id)
        if report is None:
            return self._back(object_id)
        from .views import _apply_withdraw_solid

        solid = report.solid
        withdrawn = None
        if solid:
            with transaction.atomic():
                withdrawn = _apply_withdraw_solid(
                    solid, timezone.now(), reason=WithdrawnReason.MODERATOR
                )
        if withdrawn:
            self.message_user(
                request, f"Withdrew the reported ask “{solid.description[:40]}”.",
                level=messages.SUCCESS,
            )
        else:
            self.message_user(request, "That ask can no longer be withdrawn.", level=messages.WARNING)
        return self._back(object_id)

    def retract_bid_view(self, request, object_id):
        report = self._report_for_action(request, object_id)
        if report is None:
            return self._back(object_id)
        from .views import _apply_withdraw_bid

        bid = report.bid
        applied = False
        if bid:
            with transaction.atomic():
                applied, _ = _apply_withdraw_bid(
                    bid, timezone.now(), status=BidStatus.REMOVED_BY_ADMIN
                )
        if applied:
            self.message_user(request, "Retracted the reported bid.", level=messages.SUCCESS)
        else:
            self.message_user(request, "That bid can no longer be retracted.", level=messages.WARNING)
        return self._back(object_id)

    def suspend_user_view(self, request, object_id):
        report = self._report_for_action(request, object_id)
        if report is None:
            return self._back(object_id)
        from .views import deactivate_user

        user = report.reported_user
        if user.is_active:
            with transaction.atomic():
                deactivate_user(user, timezone.now(), by_admin=True)
            self.message_user(
                request, f"Suspended {user.name} and cleaned up their live asks/bids.",
                level=messages.SUCCESS,
            )
        else:
            self.message_user(request, "That user is already suspended.", level=messages.WARNING)
        return self._back(object_id)

    def reactivate_user_view(self, request, object_id):
        report = self._report_for_action(request, object_id)
        if report is None:
            return self._back(object_id)
        from .views import reactivate_user

        user = report.reported_user
        if not user.is_active:
            with transaction.atomic():
                reactivate_user(user, timezone.now())
            self.message_user(
                request,
                f"Reactivated {user.name}. Their prior asks/bids stay closed.",
                level=messages.SUCCESS,
            )
        else:
            self.message_user(request, "That user is already active.", level=messages.WARNING)
        return self._back(object_id)

    def mark_handled_view(self, request, object_id):
        report = self._report_for_action(request, object_id)
        if report is None:
            return self._back(object_id)
        if report.handled_at is None:
            report.handled_at = timezone.now()
            report.handled_by = request.user
            report.save(update_fields=["handled_at", "handled_by"])
            self.message_user(request, "Report marked handled.", level=messages.SUCCESS)
        else:
            self.message_user(request, "Report was already handled.", level=messages.WARNING)
        return self._back(object_id)


@admin.register(UserBlock)
class UserBlockAdmin(admin.ModelAdmin):
    list_display = ("blocker", "blocked", "created_at")
    search_fields = ("blocker__name", "blocked__name")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    # Read-only support view: notifications are emitted by the app, never authored here.
    list_display = ("created_at", "type", "recipient", "actor", "read_at")
    list_filter = ("type", ("read_at", admin.EmptyFieldListFilter))
    search_fields = ("recipient__name", "actor__name")
    raw_id_fields = ("recipient", "actor", "solid", "bid", "conversation")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
