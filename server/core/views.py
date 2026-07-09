from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone

from .forms import SignupForm, SolidForm
from .models import Solid


def landing(request):
    if request.user.is_authenticated:
        return redirect("feed")
    return render(request, "landing.html")


def signup(request):
    if request.method == "POST":
        form = SignupForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            return redirect("feed")
    else:
        form = SignupForm()
    return render(request, "signup.html", {"form": form})


@login_required
def feed(request):
    now = timezone.now()
    solids = (
        Solid.objects.filter(status="open")
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .select_related("asker")
    )
    return render(request, "feed.html", {"solids": solids})


@login_required
def new_solid(request):
    if request.method == "POST":
        form = SolidForm(request.POST)
        if form.is_valid():
            solid = form.save(commit=False)
            solid.asker = request.user
            solid.save()
            messages.success(
                request,
                f"Your ask is live — it stays open until {solid.expires_at:%b %-d, %Y}.",
            )
            return redirect("feed")
    else:
        form = SolidForm()
    return render(request, "new.html", {"form": form})
