from django.contrib import admin
from django.utils import timezone

from .models import Bid, Report, Solid, User, UserBlock


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ("email", "name", "is_staff", "created_at")
    search_fields = ("email", "name")
    ordering = ("-created_at",)


@admin.register(Solid)
class SolidAdmin(admin.ModelAdmin):
    list_display = ("description", "asker", "status", "location_mode", "created_at")
    list_filter = ("status", "location_mode")
    search_fields = ("description",)


@admin.register(Bid)
class BidAdmin(admin.ModelAdmin):
    list_display = ("bidder", "solid", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("bidder__name", "solid__description")


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("created_at", "reason", "reported_user", "reporter", "context", "handled_at")
    list_filter = ("reason", ("handled_at", admin.EmptyFieldListFilter))  # unhandled = the queue
    search_fields = ("reported_user__name", "reporter__name", "details")
    raw_id_fields = ("reporter", "reported_user", "solid", "bid", "message", "handled_by")
    readonly_fields = ("created_at",)
    actions = ("mark_handled",)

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


@admin.register(UserBlock)
class UserBlockAdmin(admin.ModelAdmin):
    list_display = ("blocker", "blocked", "created_at")
    search_fields = ("blocker__name", "blocked__name")
