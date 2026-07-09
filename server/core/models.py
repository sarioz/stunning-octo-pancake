import uuid
from datetime import timedelta

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.contrib.gis.db import models
from django.utils import timezone

# Policy constant (mirrors const_solid_default_expiry in design/data-model.md).
SOLID_DEFAULT_EXPIRY_DAYS = 30


def default_solid_expiry():
    return timezone.now() + timedelta(days=SOLID_DEFAULT_EXPIRY_DAYS)


class PlaceGranularity(models.TextChoices):
    NEIGHBORHOOD = "neighborhood", "Neighborhood"
    LOCALITY = "locality", "Locality"
    REGION = "region", "Region"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        # Required non-null fields need sensible defaults for `createsuperuser`.
        extra.setdefault("name", "Admin")
        extra.setdefault("birth_year", 1970)
        extra.setdefault("adult_verified_at", timezone.now())
        extra.setdefault("no_money_agreed_at", timezone.now())
        if extra["is_staff"] is not True or extra["is_superuser"] is not True:
            raise ValueError("Superuser must have is_staff=True and is_superuser=True")
        return self._create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom user. Email login; DOB minimized to birth_year + adult_verified_at."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)  # display name, shown to others
    email = models.EmailField(unique=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    linkedin_url = models.URLField(null=True, blank=True)  # public, optional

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

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    def __str__(self):
        return f"{self.name} <{self.email}>"


class SolidStatus(models.TextChoices):
    OPEN = "open", "Open"
    IN_PROGRESS = "in_progress", "In progress"
    RESOLVED = "resolved", "Resolved"
    WITHDRAWN = "withdrawn", "Withdrawn"


class LocationMode(models.TextChoices):
    REMOTE = "remote", "Remote"
    PREFERRED = "preferred", "Preferred"
    REQUIRED = "required", "Required"


class Solid(models.Model):
    """An ask. Location (when present) is the favor's STARTING point."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    asker = models.ForeignKey(User, on_delete=models.PROTECT, related_name="solids")
    description = models.TextField()
    size_hours = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    location_mode = models.CharField(
        max_length=12, choices=LocationMode, default=LocationMode.REMOTE
    )
    location_point = models.PointField(geography=True, null=True, blank=True)  # PRIVATE (start)
    location_label = models.CharField(max_length=200, null=True, blank=True)  # PUBLIC coarse
    location_granularity = models.CharField(
        max_length=20, choices=PlaceGranularity, null=True, blank=True
    )
    location_precise_note = models.TextField(null=True, blank=True)  # PRIVATE

    expires_at = models.DateTimeField(default=default_solid_expiry, null=True, blank=True)
    status = models.CharField(max_length=12, choices=SolidStatus, default=SolidStatus.OPEN)
    actual_hours = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.description[:60]
