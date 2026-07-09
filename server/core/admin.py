from django.contrib import admin

from .models import Solid, User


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
