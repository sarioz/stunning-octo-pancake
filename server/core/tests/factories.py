from django.utils import timezone

from core.models import User


def make_user(email, name, **extra):
    return User.objects.create_user(
        email=email,
        password="pw-" + email,
        name=name,
        birth_year=1990,
        adult_verified_at=timezone.now(),
        no_money_agreed_at=timezone.now(),
        **extra,
    )
