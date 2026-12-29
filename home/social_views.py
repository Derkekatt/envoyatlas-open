from django.utils.translation import gettext, gettext_lazy
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, OperationalError
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .models import Party, PartyParticipant
from .profiles import heartbeat, public_profile
from .social_models import FriendshipRequest, UserBlock
from . import social_service as service

BUSY_MESSAGE = gettext_lazy('Kunne ikke lagre endringen. Last vennelisten på nytt og prøv igjen.')


def _contact_row(user):
    return {"user": user, "profile": public_profile(user)}


@login_required
@require_GET
def friends(request):
    user = request.user
    query = request.GET.get("q", "").strip()[:80]
    rows = []
    if len(query) >= 2:
        blocked = UserBlock.objects.filter(Q(user=user) | Q(blocked=user))
        excluded = {user.pk}
        for row in blocked:
            excluded.update((row.user_id, row.blocked_id))
        found = get_user_model().objects.filter(is_active=True).filter(
            Q(username__icontains=query) | Q(public_profile__display_name__icontains=query)
        ).exclude(pk__in=excluded).select_related("public_profile").order_by("username")[:20]
        for other in found:
            row = _contact_row(other)
            contact = FriendshipRequest.objects.filter(service.pair_query(user, other)).first()
            row["contact_status"] = contact.status if contact else ""
            rows.append(row)
    friends = [_contact_row(other) for other in service.friendship_users(user)]
    incoming = FriendshipRequest.objects.filter(recipient=user, status="pending").select_related("sender")
    outgoing = FriendshipRequest.objects.filter(sender=user, status="pending").select_related("recipient")
    invitations = (service.pending_party_invitations(user).select_related("party", "sender__public_profile")
                   .defer("party__map_snapshot", "party__geometry_snapshot"))
    seats = PartyParticipant.objects.filter(party=OuterRef("pk"), user=user)
    eligible = (Party.objects.filter(Q(owner=user) | Exists(seats), status="waiting", is_test=False)
                .defer("map_snapshot", "geometry_snapshot"))
    parties = [party for party in eligible if service.may_invite(user, party) and not service.admission_problem(party)]
    return render(request, "home/friends.html", {"query": query, "search_rows": rows, "friend_rows": friends,
        "incoming": [{"id": row.pk, **_contact_row(row.sender)} for row in incoming],
        "outgoing": [{"id": row.pk, **_contact_row(row.recipient)} for row in outgoing],
        "invitations": invitations, "blocked_rows": [_contact_row(row.blocked) for row in UserBlock.objects.filter(user=user).select_related("blocked")],
        "invite_parties": parties, "selected_party": request.GET.get("party", "")})


@login_required
@require_POST
def contact_action(request):
    action = request.POST.get("action", "")
    try:
        if action in {"accept", "decline"}:
            service.respond_friend(request.user, request.POST.get("request_id"), action == "accept")
        else:
            other = get_object_or_404(get_user_model(), pk=request.POST.get("user_id"), is_active=True)
            if action == "request":
                service.request_friend(request.user, other)
            elif action == "remove":
                service.remove_friend(request.user, other)
            elif action == "block":
                service.block_contact(request.user, other)
            elif action == "unblock":
                service.unblock_contact(request.user, other)
            elif action == "invite":
                party = get_object_or_404(Party, pk=request.POST.get("party_id"), is_test=False)
                service.invite_to_party(request.user, other, party)
            else:
                raise ValueError(gettext('Ukjent handling.'))
    except OperationalError:
        messages.error(request, BUSY_MESSAGE)
    except (ValueError, PermissionError, IntegrityError, ValidationError) as error:
        messages.error(request, str(error) if not isinstance(error, IntegrityError) else gettext('Kontaktforespørselen finnes allerede. Last siden på nytt.'))
    else:
        messages.success(request, gettext('Endringen er lagret.'))
    return redirect("friends")


@login_required
@require_POST
def invitation_action(request, invitation_id):
    try:
        if request.POST.get("action") == "decline":
            service.decline_invitation(request.user, invitation_id)
            messages.success(request, gettext('Invitasjonen er avvist.'))
            return redirect("friends")
        party = service.open_invitation(request.user, invitation_id)
    except OperationalError:
        messages.error(request, BUSY_MESSAGE)
        return redirect("friends")
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("friends")
    messages.info(request, gettext('Du har åpnet invitasjonen. Velg selv land og meld deg på. Partipassord kreves fortsatt der det er satt.'))
    return redirect("party_lobby", party_id=party.pk)


@login_required
@require_POST
def presence(request):
    try:
        heartbeat(request.user)
    except OperationalError:
        # Activity is optional; retry on the next heartbeat without failing a
        # visible action or exposing Django's database-error debug page.
        return JsonResponse({"ok": False, "retryable": True, "error": BUSY_MESSAGE}, status=409)
    return JsonResponse({"ok": True})


@login_required
@require_GET
def notifications(request):
    requests = FriendshipRequest.objects.filter(recipient=request.user, status="pending").count()
    invitations = service.pending_party_invitations(request.user).count()
    return JsonResponse({"friend_requests": requests, "party_invitations": invitations, "url": reverse("friends")})
