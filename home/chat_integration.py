"""Small HTML integration; chat permissions are checked again by every API."""
from django.utils.translation import gettext, gettext_lazy
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.urls import reverse

from .models import Party


def party_chat_config(request, party):
    if (not request.user.is_authenticated or party.is_test
            or not party.participants.filter(user=request.user).exists()):
        return None
    sentinel = "00000000-0000-0000-0000-000000000001"
    return {
        "data_url": reverse("party_chat_data", kwargs={"party_id": party.pk}),
        "action_url": reverse("party_chat_action", kwargs={"party_id": party.pk}),
        "messages_url_template": reverse("party_chat_messages", kwargs={"party_id": party.pk, "conversation_id": sentinel}).replace(sentinel, "{conversation}"),
        "page_url": reverse("party_chat", kwargs={"party_id": party.pk}),
    }


@login_required
def party_chat_page(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    config = party_chat_config(request, party)
    if config is None:
        raise PermissionDenied(gettext('Bare påmeldte deltakere kan åpne partichatten.'))
    return render(request, "home/party_chat_page.html", {
        "party": party, "chat_config": config, "chat_standalone": True,
    })
