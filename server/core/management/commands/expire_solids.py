from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import BidStatus, Solid, SolidStatus, WithdrawnReason


class Command(BaseCommand):
    help = "Auto-withdraw open solids past their expires_at (withdrawn_reason='expired')."

    def handle(self, *args, **options):
        now = timezone.now()
        # Only open solids expire; in_progress ones are left to their parties (data-model rule).
        lapsed = list(
            Solid.objects.filter(
                status=SolidStatus.OPEN, expires_at__isnull=False, expires_at__lte=now
            )
        )
        for solid in lapsed:
            with transaction.atomic():
                # Mirror the manual-withdraw cascade; open solids have no chosen bid or convo.
                solid.bids.filter(status=BidStatus.PENDING).update(
                    status=BidStatus.ASK_WITHDRAWN, updated_at=now
                )
                solid.status = SolidStatus.WITHDRAWN
                solid.withdrawn_at = now
                solid.withdrawn_reason = WithdrawnReason.EXPIRED
                solid.save(
                    update_fields=["status", "withdrawn_at", "withdrawn_reason", "updated_at"]
                )
        self.stdout.write(self.style.SUCCESS(f"Expired {len(lapsed)} solid(s)."))
