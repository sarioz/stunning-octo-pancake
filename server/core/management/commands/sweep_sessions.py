from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from core.models import Session


class Command(BaseCommand):
    help = "Delete session rows past their idle (expire_date) or absolute (absolute_expires_at) expiry."

    def handle(self, *args, **options):
        now = timezone.now()
        deleted, _ = Session.objects.filter(
            Q(expire_date__lt=now) | Q(absolute_expires_at__lt=now)
        ).delete()
        self.stdout.write(self.style.SUCCESS(f"Swept {deleted} expired session(s)."))
