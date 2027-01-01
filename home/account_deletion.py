"""Self-service account deletion.

Personal data goes at once: e-mail, profile, picture, friends, invitations,
second factors, Google link and private maps and setups. The user row stays,
renamed and deactivated, because the other players' shared game history
(participants, orders, organiser) is protected by foreign keys. Chat in
finished parties follows the normal chat retention.
"""
import logging
import secrets

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.db.models.deletion import ProtectedError
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from .social_service import _retry_busy_write

logger = logging.getLogger(__name__)
DELETED_PREFIX = "deleted-"


def is_reserved_username(username):
    return str(username or "").casefold().startswith(DELETED_PREFIX)


def is_deleted_account(user):
    return bool(user is not None and not user.is_active and str(user.get_username()).startswith(DELETED_PREFIX))


def deletion_blockers(user):
    """What the owner must finish first, as a list of {"text", "url"}."""
    from .map_job_models import MapJob
    from .models import Party
    blockers = []
    if user.is_staff or user.is_superuser:
        blockers.append({"text": gettext("Administrator- og moderatorkontoer kan ikke slettes her. Be en annen administrator om å fjerne tilgangen først."), "url": ""})
    # Only what the list shows: a whole game holds megabytes of map.
    games = Party.objects.filter(is_test=False).only("name", "owner_id", "created_at")
    waiting = games.filter(status="waiting").filter(Q(owner=user) | Q(participants__user=user)).distinct()
    for party in waiting.order_by("created_at"):
        text = (gettext("Avlys partiet «%(name)s», som du arrangerer.") if party.owner_id == user.pk
                else gettext("Forlat partiet «%(name)s» før det starter."))
        blockers.append({"text": text % {"name": party.name}, "url": reverse("party_lobby", args=[party.pk])})
    running = games.filter(status="running", participants__user=user, participants__surrendered_at__isnull=True).distinct()
    for party in running.order_by("created_at"):
        blockers.append({"text": gettext("Overgi deg i partiet «%(name)s», eller vent til det er ferdig.") % {"name": party.name},
                         "url": reverse("party_lobby", args=[party.pk])})
    if MapJob.objects.filter(owner=user, status__in=["queued", "running"]).exists():
        blockers.append({"text": gettext("Vent til kartberegningen din er ferdig, eller avbestill den."), "url": ""})
    return blockers


def _remove_or_archive(rows, now, image_names=None):
    """Delete private work; keep (archived, unpublished) what other content locks."""
    from .map_source_storage import remove_unused_source_after_commit
    from .models import MapImportDraft, MapTemplate
    for row in rows:
        try:
            with transaction.atomic():
                if isinstance(row, MapTemplate):
                    storage = row.source_image.storage
                    names = {row.source_image.name, *MapImportDraft.objects.filter(map_template=row).values_list("source_image", flat=True)}
                    row.delete()
                    for name in names:
                        remove_unused_source_after_commit(storage, name)
                else:
                    row.delete()
        except ProtectedError:
            row.archived_at, row.is_shared, row.published_data = row.archived_at or now, False, {}
            row.save(update_fields=["archived_at", "is_shared", "published_data", "updated_at"])


@_retry_busy_write
def delete_account(user):
    from .account_models import AccountSecurity, GoogleIdentity
    from .catalog import MAP_JSON, SETUP_JSON
    from .catalog_models import CatalogReaction
    from .chat_models import ChatInvitation, ChatMembership, ChatSendQuota
    from .commitment_models import CommitmentRecord
    from .cosmetics import KINDS
    from .cosmetics_models import UserCosmetic
    from .discord_models import DiscordAccount, DiscordLinkCode
    from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge, SecondFactorEmailChange
    from .map_job_models import MapJob
    from .models import MapTemplate, Party, PartyDraft, StartSetup
    from .social_models import FriendshipRequest, PartyInvitation, Profile, UserBlock
    from .two_factor_models import AdminSecondFactor
    with transaction.atomic():
        model = get_user_model()
        # The same no-op write lock as the other account writers (SQLite too).
        model.objects.filter(pk=user.pk).update(is_active=F("is_active"))
        current = model.objects.select_for_update().get(pk=user.pk)
        if not current.is_active:
            raise ValueError(gettext("Kontoen er allerede slettet."))
        if deletion_blockers(current):
            raise ValueError(gettext("Kontoen kan ikke slettes ennå. Gjør punktene i listen først."))
        now = timezone.now()
        profile = Profile.objects.select_for_update().filter(user=current).first()
        if profile:
            if profile.avatar:
                storage, name = profile.avatar.storage, profile.avatar.name
                transaction.on_commit(lambda: storage.delete(name))
            profile.display_name, profile.avatar, profile.show_presence = "", "", False
            profile.last_active, profile.dark_mode = None, False
            for kind in KINDS:
                setattr(profile, kind, "")
            profile.save()
        AccountSecurity.objects.update_or_create(user=current, defaults={
            "requires_email_verification": False, "email_verified_at": None, "pending_email": "",
            "verification_nonce": "", "verification_sent_at": None, "terms_version": "",
            "terms_accepted_at": None, "deleted_at": now})
        for rows in (EmailSecondFactorChallenge.objects.filter(user=current), SecondFactorEmailChange.objects.filter(user=current),
                     EmailSecondFactor.objects.filter(user=current), AdminSecondFactor.objects.filter(user=current),
                     GoogleIdentity.objects.filter(user=current),
                     FriendshipRequest.objects.filter(Q(sender=current) | Q(recipient=current)),
                     UserBlock.objects.filter(Q(user=current) | Q(blocked=current)),
                     PartyInvitation.objects.filter(Q(sender=current) | Q(recipient=current)),
                     ChatInvitation.objects.filter(user=current), ChatMembership.objects.filter(user=current),
                     ChatSendQuota.objects.filter(user=current), CatalogReaction.objects.filter(user=current),
                     PartyDraft.objects.filter(owner=current), MapJob.objects.filter(owner=current),
                     CommitmentRecord.objects.filter(user=current), UserCosmetic.objects.filter(user=current),
                     DiscordLinkCode.objects.filter(discord_id__in=DiscordAccount.objects.filter(user=current).values("discord_id")),
                     DiscordAccount.objects.filter(user=current)):
            rows.delete()
        # Games against the computer hold no other player's history.
        Party.objects.filter(is_test=True, practice__user=current).defer("map_snapshot", "geometry_snapshot").delete()
        own_ids = [str(pk) for pk in (*MapTemplate.objects.filter(owner=current).values_list("pk", flat=True),
                                     *StartSetup.objects.filter(owner=current).values_list("pk", flat=True))]
        # Setups first: they lock the maps they are built on. The maps themselves
        # are not read: somebody with many maps could not be deleted otherwise.
        _remove_or_archive(list(StartSetup.objects.filter(owner=current, is_builtin=False).defer(*SETUP_JSON)), now)
        _remove_or_archive(list(MapTemplate.objects.filter(owner=current, is_builtin=False).defer(*MAP_JSON)), now)
        # Other players' copies keep their content, but no longer name the creator.
        for model_class, heavy in ((MapTemplate, MAP_JSON), (StartSetup, SETUP_JSON)):
            for copy in model_class.objects.filter(attribution__source_id__in=own_ids).defer(*heavy):
                copy.attribution = {**copy.attribution, "creator": ""}
                copy.save(update_fields=["attribution", "updated_at"])
        current.username = DELETED_PREFIX + secrets.token_hex(8)
        current.email, current.first_name, current.last_name = "", "", ""
        current.set_unusable_password()
        current.is_active = False
        current.save()
    logger.info(gettext("Konto %(id)s ble slettet av eieren."), {"id": current.pk})
    return current
