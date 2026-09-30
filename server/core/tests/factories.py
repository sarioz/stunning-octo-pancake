from django.utils import timezone

from core.models import User


def make_user(username, name, **extra):
    return User.objects.create_user(
        username=username,
        password="pw-" + username,
        name=name,
        birth_year=1990,
        adult_verified_at=timezone.now(),
        no_money_agreed_at=timezone.now(),
        **extra,
    )
