"""Email verification: `email` now holds only a verified address; add `pending_email` and the
per-user send timestamps. Any existing unverified `email` moves to `pending_email`."""

from django.db import migrations, models
from django.db.models import F


def unverified_to_pending(apps, schema_editor):
    User = apps.get_model("core", "User")
    User.objects.filter(email__isnull=False, email_verified_at__isnull=True).update(
        pending_email=F("email"), email=None
    )


def pending_to_unverified(apps, schema_editor):
    # Best effort: restore pending addresses that no verified account has taken meanwhile.
    User = apps.get_model("core", "User")
    taken = set(User.objects.filter(email__isnull=False).values_list("email", flat=True))
    for user in User.objects.filter(email__isnull=True, pending_email__isnull=False):
        if user.pending_email not in taken:
            User.objects.filter(pk=user.pk).update(email=user.pending_email)
            taken.add(user.pending_email)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0021_actual_hours_whole_hours"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="pending_email",
            field=models.EmailField(blank=True, max_length=254, null=True),
        ),
        migrations.AddField(
            model_name="user",
            name="pending_email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="user",
            name="password_reset_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(unverified_to_pending, pending_to_unverified),
    ]
