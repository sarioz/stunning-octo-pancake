from django.core.management.base import BaseCommand
from django.db.models import Sum

from core.geocoding import GEOCODER_DAILY_BUDGET, GEOCODER_WINDOW_HOURS, quota_used
from core.models import GeocoderUsage


class Command(BaseCommand):
    help = "Report live geocoder call volume: rolling-window usage + recent hourly rows."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours", type=int, default=24, help="how many recent hourly rows to list"
        )

    def handle(self, *args, **options):
        used = quota_used()
        self.stdout.write(
            f"Rolling window (~{GEOCODER_WINDOW_HOURS}h): {used} / {GEOCODER_DAILY_BUDGET} used"
        )
        rows = GeocoderUsage.objects.all()[: options["hours"]]
        for row in rows:
            self.stdout.write(f"  {row.hour:%Y-%m-%d %H:00}Z  {row.count}")
        total = GeocoderUsage.objects.aggregate(n=Sum("count"))["n"] or 0
        self.stdout.write(f"All-time recorded calls: {total}")
