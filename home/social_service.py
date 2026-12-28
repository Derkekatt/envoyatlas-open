"""Server-side contact permissions; invitations never grant party admission."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
from functools import wraps
from time import monotonic, sleep

from django.db import OperationalError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import Party
from .social_models import FriendshipRequest, PartyInvitation, UserBlock

RECONTACT_DELAY = timedelta(days=1)


def expire_party_invitations(party, *, now=None):
    """A game that has started or been cancelled takes no invited players.

    Its unanswered invitations are closed, so they leave the recipients'
    lists and notification counts. Called inside the start/cancel write.
    """
    return PartyInvitation.objects.filter(party=party, status__in=["pending", "opened"]).update(
        status="expired", updated_at=now or timezone.now())


def pending_party_invitations(user):
    """Invitations the user can still act on: the game still waits for
    players and the user has no seat in it yet. Also hides older invitations
    to games that started or were cancelled before they were closed."""
    return (PartyInvitation.objects.filter(recipient=user, status="pending", party__status="waiting", party__is_test=False)
            .exclude(party__participants__user=user))


def _retry_busy_write(action):
    """Retry the entire rolled-back operation, never an individual SQL save.

    SQLite cannot upgrade some concurrent read transactions to writers. A
    fresh transaction must recheck permissions and current contact state.
    PostgreSQL and unrelated database errors keep their normal behaviour.
    """
    @wraps(action)
    @sensitive_variables()
    def wrapped(*args, **kwargs):
        deadline = monotonic() + 1.25
        for delay in (.025, .05, .1, .2, .4, None):
            try:
                return action(*args, **kwargs)
            except OperationalError as error:
                busy = "locked" in str(error).lower() or "busy" in str(error).lower()
                if (connection.vendor != "sqlite" or not busy or connection.in_atomic_block
                        or delay is None or monotonic() + delay > deadline):
                    raise
                sleep(delay)
    return wrapped


def _lock_contact_rows(rows):
    # select_for_update() alone does not lock rows on SQLite. This first
    # statement reserves the writer before any permission/state reads, even
    # when no matching row exists yet. No status or timestamp is changed.
    rows.update(status=F("status"))


def pair_query(user, other):
    return Q(sender=user, recipient=other) | Q(sender=other, recipient=user)


def contacts_blocked(user, other):
    return UserBlock.objects.filter(Q(user=user, blocked=other) | Q(user=other, blocked=user)).exists()


def are_friends(user, other):
    return FriendshipRequest.objects.filter(pair_query(user, other), status="accepted").exists() and not contacts_blocked(user, other)


def friendship_users(user):
    rows = FriendshipRequest.objects.filter(Q(sender=user) | Q(recipient=user), status="accepted").select_related("sender", "recipient")
    return [row.recipient if row.sender_id == user.pk else row.sender for row in rows]


@_retry_busy_write
def request_friend(user, other):
    if user.pk == other.pk:
        raise ValueError(gettext('Du kan ikke sende venneforespørsel til deg selv.'))
    with transaction.atomic():
        key = ":".join(str(value) for value in sorted((user.pk, other.pk)))
        _lock_contact_rows(FriendshipRequest.objects.filter(pair_key=key))
        if contacts_blocked(user, other):
            raise ValueError(gettext('Kontaktforespørsler er blokkert mellom disse kontoene.'))
        row = FriendshipRequest.objects.select_for_update().filter(pair_key=key).first()
        if row and row.status == "accepted":
            return row
        if row and row.status == "pending":
            if row.sender_id == other.pk:
                raise ValueError(gettext('Denne spilleren har allerede sendt deg en forespørsel. Godta den i innboksen.'))
            return row
        if row and row.updated_at > timezone.now() - RECONTACT_DELAY:
            raise ValueError(gettext('Vent minst ett døgn før du sender en ny forespørsel etter avvisning eller fjerning.'))
        if row:
            row.sender, row.recipient, row.status = user, other, "pending"
            row.save()
        else:
            row = FriendshipRequest.objects.create(sender=user, recipient=other)
        from .notifications import friend_requested
        friend_requested(row)
        return row


@_retry_busy_write
def respond_friend(user, request_id, accept):
    with transaction.atomic():
        _lock_contact_rows(FriendshipRequest.objects.filter(pk=request_id, recipient=user))
        row = FriendshipRequest.objects.select_for_update().select_related("sender", "recipient").filter(pk=request_id, recipient=user, status="pending").first()
        if not row:
            raise ValueError(gettext('Forespørselen finnes ikke lenger eller tilhører en annen konto.'))
        if accept and contacts_blocked(user, row.sender):
            raise ValueError(gettext('Kontaktforespørsler er blokkert mellom disse kontoene.'))
        row.status = "accepted" if accept else "declined"
        row.save(update_fields=["status", "updated_at"])
        return row


@_retry_busy_write
def remove_friend(user, other):
    with transaction.atomic():
        FriendshipRequest.objects.filter(pair_query(user, other)).update(status="removed", updated_at=timezone.now())
        PartyInvitation.objects.filter(pair_query(user, other), status="pending").update(status="cancelled", updated_at=timezone.now())


@_retry_busy_write
def block_contact(user, other):
    if user.pk == other.pk:
        raise ValueError(gettext('Du kan ikke blokkere din egen konto.'))
    with transaction.atomic():
        _lock_contact_rows(FriendshipRequest.objects.filter(pair_query(user, other)))
        UserBlock.objects.get_or_create(user=user, blocked=other)
        remove_friend(user, other)


@_retry_busy_write
def unblock_contact(user, other):
    with transaction.atomic():
        UserBlock.objects.filter(user=user, blocked=other).delete()


def admission_problem(party):
    if party.is_test:
        return gettext('Testpartier bruker ikke vanlige spillerinvitasjoner.')
    if party.status != "waiting":
        return gettext('Partiet tar ikke imot nye spillere nå.')
    from .party_rules import start_triggers
    if party.registration_deadline <= timezone.now() and "at" not in start_triggers(party):
        return gettext('Påmeldingsfristen er utløpt.')
    places = len(party.setup_snapshot.get("nations", []))
    if party.participants.count() >= places:
        return gettext('Alle spillerplassene er tatt.')
    return ""


def may_invite(user, party):
    if party.owner_id == user.pk:
        return True
    return party.access == "open" and party.participants.filter(user=user, surrendered_at__isnull=True).exists()


@_retry_busy_write
def invite_to_party(user, other, party):
    with transaction.atomic():
        _lock_contact_rows(PartyInvitation.objects.filter(party=party, recipient=other))
        party = Party.objects.select_for_update().get(pk=party.pk)
        if not may_invite(user, party):
            raise PermissionError(gettext('Bare arrangøren kan invitere til passordbeskyttede partier. Til åpne partier må du være deltaker eller arrangør.'))
        if not are_friends(user, other):
            raise ValueError(gettext('Partiinvitasjoner kan bare sendes til godkjente venner uten blokkering.'))
        problem = admission_problem(party)
        if problem:
            raise ValueError(problem)
        if party.participants.filter(user=other).exists():
            raise ValueError(gettext('Vennen har allerede en spillerplass i partiet.'))
        row = PartyInvitation.objects.select_for_update().filter(party=party, recipient=other).first()
        if row and row.status == "pending":
            return row
        if row and row.updated_at > timezone.now() - RECONTACT_DELAY:
            raise ValueError(gettext('Vent minst ett døgn før du sender denne partiinvitasjonen på nytt.'))
        if row:
            row.sender, row.status = user, "pending"
            row.save(update_fields=["sender", "status", "updated_at"])
        else:
            row = PartyInvitation.objects.create(party=party, sender=user, recipient=other)
        from .notifications import party_invited
        party_invited(row)
        return row


@_retry_busy_write
def open_invitation(user, invitation_id):
    with transaction.atomic():
        _lock_contact_rows(PartyInvitation.objects.filter(pk=invitation_id, recipient=user))
        row = PartyInvitation.objects.select_for_update().select_related("party", "sender").filter(pk=invitation_id, recipient=user, status__in=["pending", "opened"]).first()
        if not row:
            raise ValueError(gettext('Invitasjonen finnes ikke lenger eller tilhører en annen konto.'))
        if contacts_blocked(user, row.sender) or not may_invite(row.sender, row.party):
            raise ValueError(gettext('Invitasjonen er ikke lenger tilgjengelig.'))
        problem = admission_problem(row.party)
        if problem:
            raise ValueError(problem)
        row.status = "opened"
        row.save(update_fields=["status", "updated_at"])
        # This grants no password exception, membership, or nation.
        return row.party


@_retry_busy_write
def decline_invitation(user, invitation_id):
    with transaction.atomic():
        PartyInvitation.objects.filter(pk=invitation_id, recipient=user, status="pending").update(
            status="declined", updated_at=timezone.now())
