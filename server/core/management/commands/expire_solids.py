from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import BidStatus, Solid, SolidStatus, WithdrawnReason


class Command(BaseCommand):
    help = "Auto-withdraw open solids past their expires_at (withdrawn_reason='expired')."

    def handle(self, *args, **options):
        now = timezone.now()
        # Only open solids expire; in_progress ones are left to their parties (data-model rule).
        candidate_ids = list(
            Solid.objects.filter(
                status=SolidStatus.OPEN, expires_at__isnull=False, expires_at__lte=now
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        expired = 0
        for pk in candidate_ids:
            with transaction.atomic():
                # Re-check under a row lock: between the scan and now the owner may have
                # extended it, a bid may have been chosen, or it may have been withdrawn.
                solid = Solid.objects.select_for_update().get(pk=pk)
                if solid.status != SolidStatus.OPEN or not solid.is_lapsed:
                    continue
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
                expired += 1
        self.stdout.write(self.style.SUCCESS(f"Expired {expired} solid(s)."))
