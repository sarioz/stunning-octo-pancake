from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.geocoding import boot_check_geocoder


class Command(BaseCommand):
    help = (
        "Verify a live geocoder call can be made. Exits non-zero if not, so the container "
        "entrypoint refuses to boot a server that can't geocode (home addresses, non-remote "
        "solids). The stub is accepted only in DEBUG or when GEOCODER_ALLOW_STUB=1."
    )

    def handle(self, *args, **options):
        allow_stub = settings.DEBUG or getattr(settings, "GEOCODER_ALLOW_STUB", False)
        ok, message = boot_check_geocoder(allow_stub=allow_stub)
        if not ok:
            raise CommandError(message)
        self.stdout.write(self.style.SUCCESS(message))
