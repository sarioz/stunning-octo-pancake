from django.contrib import admin

from .models import Bid, Solid, User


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
