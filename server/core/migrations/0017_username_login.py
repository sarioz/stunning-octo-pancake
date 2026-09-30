import re

from django.db import migrations, models

# Frozen copies of the policy at the time of this migration (migrations must not import live
# constants, which may change later). Mirrors core.models.USERNAME_* as of this change.
MIN_LEN = 3
MAX_LEN = 30
PATTERN = "^[a-z0-9]{3,30}$"


def backfill_usernames(apps, schema_editor):
    """Give every existing account a valid, unique username derived from its email's local
    part (lowercased, non-alphanumerics dropped, padded/truncated to the length bounds, with a
    numeric suffix on collision). Empty databases — the dev and test DBs at the time — are a
    no-op; this exists so databases that still hold accounts (e.g. a container volume) migrate."""
    User = apps.get_model("core", "User")
    taken = set()
    for user in User.objects.order_by("created_at", "id"):
        base = re.sub(r"[^a-z0-9]", "", (user.email or "").split("@")[0].lower())
        if len(base) < MIN_LEN:
            base = (base + "user")[:MAX_LEN]
        candidate, n = base[:MAX_LEN], 1
        while candidate in taken:
            n += 1
            suffix = str(n)
            candidate = base[: MAX_LEN - len(suffix)] + suffix
        taken.add(candidate)
        user.username = candidate
        user.save(update_fields=["username"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0016_geocoderthrottle"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="username",
            field=models.CharField(max_length=MAX_LEN, null=True),
        ),
        migrations.RunPython(backfill_usernames, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="user",
            name="username",
            field=models.CharField(max_length=MAX_LEN, unique=True),
        ),
        migrations.AlterField(
            model_name="user",
            name="email",
            field=models.EmailField(blank=True, max_length=254, null=True, unique=True),
        ),
        migrations.AddConstraint(
            model_name="user",
            constraint=models.CheckConstraint(
                condition=models.Q(("username__regex", PATTERN)),
                name="username_lowercase_alnum",
            ),
        ),
    ]
