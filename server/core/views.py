from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, F, IntegerField, Q, Sum, When
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from .collectibles import earned_solids
from .forms import BidForm, EditProfileForm, ResolveForm, SignupForm, SolidForm
from .models import (
    CONVERSATION_GRACE_DAYS,
    Bid,
    BidStatus,
    Conversation,
    Message,
    Solid,
    SolidStatus,
    User,
)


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
def profile(request, user_id):
    person = get_object_or_404(User, pk=user_id, is_active=True)

    # History is derived, not stored (no counters to drift) — see data-model.md.
    completed = Bid.objects.filter(bidder=person, status=BidStatus.FULFILLED).aggregate(
        n=Count("id"), hours=Sum("solid__actual_hours")
    )
    resolved = Solid.objects.filter(asker=person, status=SolidStatus.RESOLVED).aggregate(
        n=Count("id"), hours=Sum("actual_hours")
    )

    return render(
        request,
        "profile.html",
        {
            "person": person,
            "is_self": person.id == request.user.id,
            "collection": earned_solids(person),
            "completed_count": completed["n"] or 0,
            "completed_hours": completed["hours"] or 0,
            "resolved_count": resolved["n"] or 0,
            "resolved_hours": resolved["hours"] or 0,
        },
    )


@login_required
def edit_profile(request):
    if request.method == "POST":
        form = EditProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated.")
            return redirect("profile", user_id=request.user.id)
    else:
        form = EditProfileForm(instance=request.user)
    return render(request, "edit_profile.html", {"form": form})


@login_required
def my_solids(request):
    # One lookup of the caller's conversations, keyed by the bid they anchor to,
    # so both asks and bids can link to a thread without per-row queries.
    convo_by_bid = {
        c.bid_id: c.id
        for c in Conversation.objects.filter(Q(asker=request.user) | Q(helper=request.user))
    }

    status_rank = Case(
        When(status=SolidStatus.OPEN, then=0),
        When(status=SolidStatus.IN_PROGRESS, then=1),
        When(status=SolidStatus.RESOLVED, then=2),
        When(status=SolidStatus.WITHDRAWN, then=3),
        output_field=IntegerField(),
    )
    asks = (
        Solid.objects.filter(asker=request.user)
        .annotate(
            pending_bids=Count("bids", filter=Q(bids__status=BidStatus.PENDING)),
            status_rank=status_rank,
        )
        .select_related("chosen_bid__bidder")
        .order_by("status_rank", "-created_at")
    )
    ask_rows = [
        {"solid": s, "pending_bids": s.pending_bids, "convo_id": convo_by_bid.get(s.chosen_bid_id)}
        for s in asks
    ]

    my_bids = (
        Bid.objects.filter(bidder=request.user)
        .select_related("solid__asker")
        .order_by("-created_at")
    )
    bid_rows = [{"bid": b, "convo_id": convo_by_bid.get(b.id)} for b in my_bids]

    return render(request, "my_solids.html", {"ask_rows": ask_rows, "bid_rows": bid_rows})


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

    # Surface the conversation to its participants once a bid is chosen.
    if solid.chosen_bid_id:
        convo = Conversation.objects.filter(bid_id=solid.chosen_bid_id).first()
        if convo and convo.is_participant(request.user):
            context["conversation"] = convo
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
        # Messaging unlocks here: one thread per chosen bid (participants denormalized).
        Conversation.objects.create(
            bid=bid, solid=solid, asker=solid.asker, helper=bid.bidder
        )
    messages.success(request, f"You chose {bid.bidder.name}. Time to arrange the details.")
    return redirect("solid_detail", solid_id=solid.id)


@login_required
@require_POST
def resolve_solid(request, solid_id):
    solid = get_object_or_404(Solid, pk=solid_id)
    if solid.asker_id != request.user.id:
        return HttpResponseForbidden("Only the asker can resolve this solid.")
    if solid.status != SolidStatus.IN_PROGRESS:
        messages.error(request, "Only an in-progress solid can be resolved.")
        return redirect("solid_detail", solid_id=solid.id)

    form = ResolveForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the actual hours spent (a positive number).")
        return redirect("solid_detail", solid_id=solid.id)

    now = timezone.now()
    with transaction.atomic():
        solid.status = SolidStatus.RESOLVED
        solid.actual_hours = form.cleaned_data["actual_hours"]
        solid.resolved_at = now
        solid.save(update_fields=["status", "actual_hours", "resolved_at", "updated_at"])
        # Chosen bid is fulfilled; other still-pending bids close as resolved-by-another.
        Bid.objects.filter(pk=solid.chosen_bid_id).update(
            status=BidStatus.FULFILLED, updated_at=now
        )
        solid.bids.filter(status=BidStatus.PENDING).update(
            status=BidStatus.ASK_RESOLVED_BY_ANOTHER, updated_at=now
        )
        # Winning thread stays readable through the grace window; the sweep archives it later.
        Conversation.objects.filter(bid_id=solid.chosen_bid_id).update(
            grace_until=now + timedelta(days=CONVERSATION_GRACE_DAYS)
        )
    messages.success(
        request, f"Marked resolved — {solid.actual_hours}h. Thanks for closing the loop."
    )
    return redirect("solid_detail", solid_id=solid.id)


@login_required
def inbox(request):
    convos = (
        Conversation.objects.filter(Q(asker=request.user) | Q(helper=request.user))
        .select_related("solid", "asker", "helper")
        .order_by(F("last_message_at").desc(nulls_last=True))
    )
    threads = [
        {
            "convo": c,
            "other": c.other_party(request.user),
            "unread": c.unread_for(request.user),
        }
        for c in convos
    ]
    return render(request, "inbox.html", {"threads": threads})


def _read_field(convo, user):
    return "asker_last_read_at" if user.id == convo.asker_id else "helper_last_read_at"


def _serialize_message(message, user):
    return {
        "id": str(message.id),
        "sender": message.sender.name,
        "mine": message.sender_id == user.id,
        "body": message.body,
        "created_at": message.created_at.isoformat(),  # cursor for the next poll
        "display_time": timezone.localtime(message.created_at).strftime("%b %-d, %H:%M"),
    }


@login_required
def conversation_detail(request, conversation_id):
    convo = get_object_or_404(
        Conversation.objects.select_related("solid", "asker", "helper"), pk=conversation_id
    )
    if not convo.is_participant(request.user):
        raise Http404  # don't leak existence to non-participants
    thread_messages = list(convo.messages.select_related("sender").all())

    # Advance this participant's read marker (server-rendered stand-in for POST /read).
    Conversation.objects.filter(pk=convo.id).update(
        **{_read_field(convo, request.user): timezone.now()}
    )

    cursor = thread_messages[-1].created_at.isoformat() if thread_messages else ""
    return render(
        request,
        "conversation.html",
        {
            "convo": convo,
            "other": convo.other_party(request.user),
            "thread_messages": thread_messages,
            "writable": convo.is_writable(),
            "cursor": cursor,
        },
    )


@login_required
def messages_feed(request, conversation_id):
    """JSON of messages newer than ?after=<iso>. Polled by the thread page for live updates."""
    convo = get_object_or_404(
        Conversation.objects.select_related("asker", "helper"), pk=conversation_id
    )
    if not convo.is_participant(request.user):
        raise Http404

    qs = convo.messages.select_related("sender").all()
    after = request.GET.get("after")
    if after:
        dt = parse_datetime(after)
        if dt is not None:
            qs = qs.filter(created_at__gt=dt)
    new_messages = list(qs)

    # Seeing new messages advances the reader's marker; skip the write when nothing is new.
    if new_messages:
        Conversation.objects.filter(pk=convo.id).update(
            **{_read_field(convo, request.user): timezone.now()}
        )
    return JsonResponse(
        {
            "messages": [_serialize_message(m, request.user) for m in new_messages],
            "writable": convo.is_writable(),
        }
    )


@login_required
@require_POST
def post_message(request, conversation_id):
    convo = get_object_or_404(Conversation, pk=conversation_id)
    wants_json = request.headers.get("x-requested-with") == "XMLHttpRequest"

    if not convo.is_participant(request.user):
        raise Http404
    if not convo.is_writable():
        if wants_json:
            return JsonResponse({"error": "read_only"}, status=409)
        messages.error(request, "This conversation is read-only.")
        return redirect("conversation", conversation_id=convo.id)

    body = request.POST.get("body", "").strip()
    if not body:
        if wants_json:
            return JsonResponse({"error": "empty"}, status=400)
        messages.error(request, "Message can't be empty.")
        return redirect("conversation", conversation_id=convo.id)

    now = timezone.now()
    with transaction.atomic():
        message = Message.objects.create(conversation=convo, sender=request.user, body=body)
        # Bump the inbox sort key; the sender has by definition read up to their own message.
        Conversation.objects.filter(pk=convo.id).update(
            last_message_at=now, **{_read_field(convo, request.user): now}
        )
    if wants_json:
        return JsonResponse({"message": _serialize_message(message, request.user)})
    return redirect("conversation", conversation_id=convo.id)
