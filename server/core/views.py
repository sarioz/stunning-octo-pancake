from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import BidForm, SignupForm, SolidForm
from .models import Bid, BidStatus, Solid, SolidStatus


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


@login_required
def solid_detail(request, solid_id):
    solid = get_object_or_404(Solid.objects.select_related("asker", "chosen_bid"), pk=solid_id)
    is_asker = solid.asker_id == request.user.id

    context = {"solid": solid, "is_asker": is_asker}
    if is_asker:
        context["bids"] = solid.bids.select_related("bidder").all()
    else:
        my_bid = solid.bids.filter(bidder=request.user).first()
        context["my_bid"] = my_bid
        context["can_bid"] = (
            my_bid is None and solid.status == SolidStatus.OPEN
        )
        context["bid_form"] = BidForm()
    return render(request, "detail.html", context)


@login_required
@require_POST
def place_bid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id == request.user.id:
        return HttpResponseForbidden("You can't bid on your own solid.")
    if solid.status != SolidStatus.OPEN:
        messages.error(request, "This solid is no longer open for bids.")
        return redirect("solid_detail", solid_id=solid.id)

    if solid.bids.filter(bidder=request.user).exists():
        messages.error(request, "You've already bid on this solid.")
        return redirect("solid_detail", solid_id=solid.id)

    form = BidForm(request.POST)
    if form.is_valid():
        bid = form.save(commit=False)
        bid.solid = solid
        bid.bidder = request.user
        try:
            # Savepoint so the UNIQUE(solid, bidder) backstop, if it fires on a
            # concurrent double-submit, rolls back only this insert — not the request.
            with transaction.atomic():
                bid.save()
            messages.success(request, "Your bid is in. You'll hear back if it's chosen.")
        except IntegrityError:
            messages.error(request, "You've already bid on this solid.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def choose_bid(request, bid_id):
    bid = get_object_or_404(Bid.objects.select_related("solid", "bidder"), pk=bid_id)
    solid = bid.solid
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can choose a bid.")
    if solid.status != SolidStatus.OPEN or bid.status != BidStatus.PENDING:
        messages.error(request, "That bid can no longer be chosen.")
        return redirect("solid_detail", solid_id=solid.id)

    with transaction.atomic():
        bid.status = BidStatus.CHOSEN
        bid.save(update_fields=["status", "updated_at"])
        solid.status = SolidStatus.IN_PROGRESS
        solid.chosen_bid = bid
        solid.save(update_fields=["status", "chosen_bid", "updated_at"])
    messages.success(request, f"You chose {bid.bidder.name}. Time to arrange the details.")
    return redirect("solid_detail", solid_id=solid.id)
