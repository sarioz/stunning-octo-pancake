from django.contrib.postgres.operations import CreateExtension
from django.db import migrations


class Migration(migrations.Migration):
    """Enable PostGIS. Ordered before 0001 (which adds geography columns) via run_before,
    so a freshly built database — the test DB, or a container — has the extension in place.
    CREATE EXTENSION IF NOT EXISTS, so it's a no-op where PostGIS already exists."""

    run_before = [("core", "0001_initial")]

    dependencies = []

    operations = [CreateExtension("postgis")]
