"""Locked party snapshots, admission and safely scheduled initialisation."""
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
import secrets

from django.contrib.auth.hashers import check_password, make_password
from django import forms
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .access import check_new_content
from .models import Party, PartyDraft, PartyParticipant, StartSetup
from .party_forms import PartySettingsForm
from .setup_service import export_setup, home_nations, homes_by_nation, set_homes, validate_setup
from .party_rules import (default_rules, party_rules, validate_rules, validate_start_selection,
                          evaluate_victory, log_event, resolve_start_units, start_triggers)
from .party_timing import DEFAULT_SECONDS, duration_fields, phase_duration


SETTINGS_FIELDS = ("name", "description", "access", "assignment", "movement_days", "retreat_hours", "build_hours", "start_mode", "start_year", "public_spectators")


def nation_rows(setup_data):
    return deepcopy(setup_data.get("nations", []))


ADMISSION_UNLOCK_SALT = "envoyatlas.party-admission-unlock.v1"


def check_party_password(party, password):
    return party.access == "password" and bool(party.password_hash) and check_password(password or "", party.password_hash)


def admission_unlock_marker(party):
    """Proof, kept in the visitor's own session, that they gave the party password.

    It is bound to the stored hash: when the organiser changes the password,
    every earlier proof stops working. The password itself is never stored.
    """
    return salted_hmac(ADMISSION_UNLOCK_SALT, f"{party.pk}:{party.password_hash}", algorithm="sha256").hexdigest()


def admission_marker_valid(party, marker):
    return (party.access == "password" and bool(party.password_hash) and bool(marker)
            and constant_time_compare(str(marker), admission_unlock_marker(party)))


INVITE_LINK_SALT = "envoyatlas.party-invite-link.v1"


def invite_token(party):
    """The secret part of a password game's invite link (9 December 2026).

    Whoever opens the link may join without typing the password, so the link
    is as secret as the password. It is bound to the stored hash: when the
    organiser changes the password, every earlier link stops working. It is
    derived, not stored, and reveals nothing about the password.
    """
    return salted_hmac(INVITE_LINK_SALT, f"{party.pk}:{party.password_hash}", algorithm="sha256").hexdigest()[:32]


def invite_token_valid(party, token):
    return (party.access == "password" and bool(party.password_hash) and bool(token)
            and constant_time_compare(str(token), invite_token(party)))


def invite_url(party):
    """The full link the organiser (or a player in an open game) copies and
    sends: the lobby itself for an open game, the secret link for a password
    game. "" when there is nothing to invite to."""
    from django.conf import settings
    from django.urls import reverse
    if party.status != "waiting" or party.is_test:
        return ""
    if party.access == "password":
        if not party.password_hash:
            return ""
        path = reverse("party_invite", kwargs={"party_id": party.pk, "token": invite_token(party)})
    else:
        path = reverse("party_lobby", kwargs={"party_id": party.pk})
    return settings.ACCOUNT_SITE_URL.rstrip("/") + path


def admission_nations(party):
    """Playable countries as shown before joining: colour, start strength and
    whether the seat is taken. Never who took it."""
    data = party.setup_snapshot or {}
    taken = set(party.participants.exclude(nation__isnull=True).exclude(nation="").values_list("nation", flat=True))
    centres = data.get("supply_centers", {})
    units = data.get("units", [])
    return [{"id": nation["id"], "name": nation.get("name", nation["id"]), "color": nation.get("color", "#cccccc"),
             "taken": nation["id"] in taken,
             "supply_centres": sum(owner == nation["id"] for owner in centres.values()),
             "units": sum(unit.get("nation") == nation["id"] for unit in units)}
            for nation in data.get("nations", [])]


def settings_initial(source):
    if isinstance(source, Party):
        initial = {field: getattr(source, field) for field in SETTINGS_FIELDS}
        initial["registration_deadline"] = timezone.localtime(source.registration_deadline)
        rules = party_rules(source)
        initial.update(rules_initial(rules))
        from .party_rules import START_TRIGGERS, start_triggers
        triggers = start_triggers(source)
        initial["start_triggers"] = [trigger for trigger in START_TRIGGERS if trigger in triggers]
        initial["start_triggers_shown"] = "1"
        return initial
    initial = deepcopy(source.settings_data)
    initial.pop("_opened_party_id", None)
    if initial.get("registration_deadline"):
        from django.utils.dateparse import parse_datetime
        value = initial["registration_deadline"]
        initial["registration_deadline"] = parse_datetime(value) or value
    if not initial.get("build_rule") and ("coring_enabled" in initial or "imperial_rules" in initial):
        # Drafts saved before the single build-rule choice.
        initial["build_rule"] = ("imperial" if initial.get("imperial_rules") else
                                 "coring" if initial.get("coring_enabled") else "standard")
    if "start_triggers" not in initial and initial.get("start_mode"):
        # Drafts saved before the start choices were check boxes.
        from .party_rules import START_TRIGGERS, triggers_from
        triggers = triggers_from(initial["start_mode"])
        initial["start_triggers"] = [trigger for trigger in START_TRIGGERS if trigger in triggers]
        initial["start_triggers_shown"] = "1"
    return initial


def rules_initial(rules):
    start, victory, auto = rules["start_units"], rules["victory"], rules["auto"]
    values = {"rules_version": "1", "start_units_mode": start["mode"], "start_units_hours": start["hours"],
              "minimum_players": auto["minimum"], "unfilled_action": auto["unfilled"],
              "confirm_neutralize": auto["unfilled"] == "neutralize",
              "victory_sc_enabled": bool(victory.get("sc")), "victory_sc_target": victory.get("sc"),
              "victory_territories_enabled": bool(victory.get("territories")), "victory_territories_target": victory.get("territories"),
              "victory_full": victory.get("full", False), "victory_limit_enabled": bool(victory.get("movement_limit")),
              "victory_limit_target": victory.get("movement_limit"), "victory_surrender": victory.get("surrender", False)}
    values["early_finish"] = rules.get("phase", {}).get("early_finish", False)
    limit = rules.get("inactivity", {}).get("surrender_after")
    values["inactivity_enabled"] = bool(limit)
    values["inactivity_rounds"] = limit or 3
    minimum = rules.get("commitment", {}).get("minimum")
    values["commitment_minimum_enabled"] = bool(minimum)
    values["commitment_minimum"] = minimum or 70
    values["game_master"] = bool(rules.get("game_master", {}).get("enabled"))
    from .battles import battles_enabled
    values["battles"] = battles_enabled(rules)
    variants = rules.get("variants", {})
    values["coring_enabled"] = variants.get("coring", False)
    values["imperial_rules"] = variants.get("imperial", False)
    values["build_rule"] = ("anywhere" if variants.get("build_anywhere") else "imperial" if values["imperial_rules"]
                            else "coring" if values["coring_enabled"] else "standard")
    values["anonymous_chat"] = bool(rules.get("chat", {}).get("anonymous"))
    from .party_rules import press_mode
    values["chat_press"] = press_mode(rules)
    values["fog_mode"] = rules.get("fog", {}).get("mode") or ""
    from .substitutes import substitute_mode
    values["substitutes"] = substitute_mode(rules)
    from .computer_seats import computer_enabled, computer_level
    values["computer_players"] = computer_enabled(rules)
    values["computer_level"] = computer_level(rules)
    values.update(duration_fields(rules.get("timers", {})))
    return values


def save_draft_settings(draft, cleaned_data):
    data = {field: cleaned_data[field] for field in SETTINGS_FIELDS}
    data["registration_deadline"] = cleaned_data["registration_deadline"].isoformat()
    timing_fields = {phase + suffix for phase in DEFAULT_SECONDS for suffix in ("_duration", "_unit")}
    for key, value in cleaned_data.items():
        if key.startswith(("victory_", "start_units_", "inactivity_", "commitment_")) or key in {"game_master", "battles", "minimum_players", "unfilled_action", "confirm_neutralize", "rules_version", "timers", "early_finish", "coring_enabled", "imperial_rules", "build_rule", "anonymous_chat", "fog_mode", "chat_press", "start_triggers", "start_triggers_shown", "substitutes", "computer_players", "computer_level"} or key in timing_fields:
            data[key] = deepcopy(value)
    if cleaned_data.get("rules"):
        data.update(rules_initial(cleaned_data["rules"]))
        data["rules"] = deepcopy(cleaned_data["rules"])
    draft.settings_data = data
    if data["access"] == "open":
        draft.password_hash = ""
    elif cleaned_data.get("party_password"):
        draft.password_hash = make_password(cleaned_data["party_password"])


def save_partial_draft_settings(draft, form):
    """Drafts may be incomplete; preserve typed fields and hash secrets at once."""
    data = deepcopy(draft.settings_data)
    for name in form.fields:
        if name == "party_password":
            continue
        if name not in form.data and not isinstance(form.fields[name], (forms.BooleanField, forms.MultipleChoiceField)):
            continue
        raw = (form.data.getlist(name) if hasattr(form.data, "getlist") else form.data.get(name, [])) if isinstance(form.fields[name], forms.MultipleChoiceField) else form.data.get(name, "")
        try:
            value = form.fields[name].clean(raw)
        except ValidationError:
            value = str(raw)[:5000 if name == "description" else 200]
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        data[name] = value
    draft.settings_data = data
    password = form.data.get("party_password", "")
    if data.get("access") == "open":
        draft.password_hash = ""
    elif password:
        try:
            password = form.fields["party_password"].clean(password)
        except ValidationError:
            pass
        else:
            draft.password_hash = make_password(password)


def victory_target(board):
    count = sum(bool(region.get("supply_center")) for region in board.get("regions", []))
    if count == 0:
        raise ValueError(gettext('Kartet må ha forsyningssentre før et parti kan opprettes.'))
    return count // 2 + 1


def open_registration(draft_id, user):
    """Lock the chosen setup's own map version; never copy later map edits."""
    with transaction.atomic():
        if not PartyDraft.objects.filter(pk=draft_id, owner=user).update(updated_at=timezone.now()):
            raise ValueError(gettext('Du kan bare åpne ditt eget partiutkast.'))
        draft = PartyDraft.objects.select_related("setup", "map_template").get(pk=draft_id, owner=user)
        existing = draft.settings_data.get("_opened_party_id")
        if existing:
            return Party.objects.get(pk=existing, owner=user)
        if not draft.map_template_id or not draft.setup_id:
            raise ValueError(gettext('Velg kart og startoppsett først.'))
        setup = StartSetup.objects.select_for_update().get(pk=draft.setup_id)
        from .catalog import available_setups, owns_setup, published_setup_view
        if setup.map_template_id != draft.map_template_id:
            raise ValueError(gettext('Startoppsettet må tilhøre valgt kart.'))
        if not owns_setup(user, setup):
            # Another creator's setup is used through its current publication.
            # It must still be available, and the party freezes that snapshot.
            if not available_setups(user).filter(pk=setup.pk).exists():
                raise ValueError(gettext('Startoppsettet er ikke lenger publisert. Velg et annet startoppsett.'))
            setup = published_setup_view(user, setup)
        player_units = draft.settings_data.get("start_units_mode") == "players"
        normalized = _validate_party_setup(setup.setup_data, setup.map_rules, player_units=player_units)
        rules = export_setup(normalized, setup.map_rules, setup_id=str(setup.pk), require_ready=not player_units)
        from .godip_export import export_map, validate_export_geometry
        validate_export_geometry(setup.map_rules, setup.map_geometry)
        board = export_map(setup.map_rules)
        form = PartySettingsForm(settings_initial(draft), password_exists=bool(draft.password_hash), board=board, setup=normalized)
        if not form.is_valid():
            raise ValueError(gettext('Fullfør partiinnstillingene og sett en påmeldingsfrist fram i tid.'))
        values = form.cleaned_data
        # Refuse to open registration if this exact editor-created snapshot
        # cannot be initialized. Starting later still obtains a fresh position.
        from .engine_runtime import initialize_position
        initialize_position(board, rules)
        check_new_content(user)
        party = Party.objects.create(owner=user,
            **{field: values[field] for field in SETTINGS_FIELDS},
            registration_deadline=values["registration_deadline"],
            password_hash=draft.password_hash if values["access"] == "password" else "",
            map_name=setup.map_name, setup_name=setup.name,
            map_snapshot=deepcopy(board), geometry_snapshot=deepcopy(setup.map_geometry),
            setup_snapshot=deepcopy(normalized), setup_rules=deepcopy(rules), victory_sc=victory_target(board),
            rules=deepcopy(values["rules"]), territories=deepcopy(normalized.get("territories", {})))
        draft.settings_data["_opened_party_id"] = str(party.pk)
        draft.step = 4
        draft.save(update_fields=["settings_data", "step", "updated_at"])
        return party


def _write_lock(party_id):
    # A write BEFORE any admission reads serialises SQLite too. A SELECT FOR
    # UPDATE alone is ignored by SQLite and would allow two claims on the last slot.
    if not Party.objects.filter(pk=party_id).update(admission_revision=F("admission_revision") + 1):
        raise ValueError(gettext('Partiet finnes ikke.'))
    return Party.objects.get(pk=party_id)


def _validate_party_setup(data, board, *, player_units=False):
    normalized = validate_setup(data, board, require_ready=not player_units)
    if player_units:
        if len(normalized["nations"]) < 2:
            raise ValueError(gettext('Startoppsettet må ha minst to land.'))
        homes = homes_by_nation(normalized)
        for nation in normalized["nations"]:
            if not any(owner == nation["id"] for owner in normalized["supply_centers"].values()) or not homes[nation["id"]]:
                raise ValueError((gettext('%(name)s må ha startsenter og hjemmesenter også ved valg av startenheter.') % {'name': nation['name']}))
    return normalized


def join_party(party_id, user, *, nation=None, password="", unlock_marker="", via_discord=False):
    with transaction.atomic():
        party = _write_lock(party_id)
        existing = party.participants.filter(user=user).first()
        if existing:
            # Admission is a confirmed, durable choice. A retried request or
            # stale browser tab may reuse it, but must never claim a new seat.
            return existing
        if party.status != "waiting":
            raise ValueError(gettext('Påmeldingen er stengt for dette partiet.'))
        if party.is_test:
            raise PermissionError(gettext('Testpartier bruker administratorens egne testplasser.'))
        if not via_discord:
            from .discord_models import DiscordGame
            if DiscordGame.objects.filter(party=party, server_only=True).exists():
                # Discord games are for the members of that server: the bot
                # gives them their channels when the game starts.
                raise ValueError(gettext('Dette partiet spilles på en Discord-server. Meld deg på i lobbykanalen der.'))
        if party.registration_deadline <= timezone.now() and "at" not in start_triggers(party):
            raise ValueError(gettext('Påmeldingsfristen er utløpt. Arrangøren må forlenge den.'))
        from .game_master import game_master_enabled
        if game_master_enabled(party) and party.owner_id == user.pk:
            raise ValueError(gettext('Du er spilleder i dette partiet og kan ikke spille selv.'))
        from .commitment import admission_problem as commitment_problem
        problem = commitment_problem(party, user)
        if problem:
            raise ValueError(problem)
        # The proof is checked against the locked row, so a password changed
        # after the visitor unlocked the map still requires the new password.
        if (party.access == "password" and not admission_marker_valid(party, unlock_marker)
                and not check_password(password, party.password_hash)):
            raise ValueError(gettext('Feil partipassord.'))
        participants = list(party.participants.all())
        nations = nation_rows(party.setup_snapshot)
        if len(participants) >= len(nations):
            raise ValueError(gettext('Alle spillerplassene er tatt.'))
        if party.assignment == "choose":
            ids = {item["id"] for item in nations}
            if nation not in ids:
                raise ValueError(gettext('Velg et spillbart land fra oppsettet.'))
            if any(item.nation == nation for item in participants):
                raise ValueError(gettext('Dette landet er allerede valgt. Velg et annet.'))
        else:
            nation = None
        return PartyParticipant.objects.create(party=party, user=user, nation=nation)


def start_selection_status(party, nation):
    """Check the user's stored choice without changing it or other powers."""
    state = {"saved": False, "problem": "", "units": []}
    if not nation or party_rules(party)["start_units"]["mode"] != "players":
        return state
    selected = party.start_selections.get(nation)
    if selected is None:
        return state
    try:
        state["units"] = validate_start_selection(party, nation, selected)
    except ValueError as error:
        state["problem"] = gettext('De lagrede startenhetene passer ikke gjeldende startoppsett: %(reason)s') % {"reason": error}
    else:
        state["saved"] = True
    return state


def leave_party(party_id, user):
    with transaction.atomic():
        party = _write_lock(party_id)
        if party.status != "waiting":
            raise ValueError(gettext('Du kan bare forlate et parti som venter på start.'))
        participant = party.participants.filter(user=user).first()
        if participant is None:
            # The lock above counts as a change of the game. Somebody who is
            # not in it must not make the organiser confirm the start again.
            transaction.set_rollback(True)
            return
        if participant.nation in party.start_selections:
            party.start_selections = deepcopy(party.start_selections)
            party.start_selections.pop(participant.nation, None)
            party.save(update_fields=["start_selections", "updated_at"])
        from .chat_service import revoke_party_memberships
        revoke_party_memberships(party, user)
        participant.delete()


def update_settings(party_id, user, data):
    with transaction.atomic():
        party = _write_lock(party_id)
        if party.owner_id != user.pk:
            raise PermissionError(gettext('Bare arrangøren kan endre innstillingene.'))
        if party.status != "waiting":
            raise ValueError(gettext('Innstillinger kan bare endres før partiet starter.'))
        joined = party.participants.exists()
        if joined and data.get("assignment", party.assignment) != party.assignment:
            raise ValueError(gettext('Landfordeling kan ikke endres etter påmelding. Lag et nytt parti med tilpasset oppsett.'))
        form = PartySettingsForm(data, initial=settings_initial(party), password_exists=bool(party.password_hash), participants_exist=joined,
                                 board=party.map_snapshot, setup=party.setup_snapshot)
        if not form.is_valid():
            return party, form
        if form.cleaned_data["rules"].get("game_master", {}).get("enabled") and party.participants.filter(user=user).exists():
            form.add_error("game_master", gettext('Du er påmeldt som spiller. Forlat spillerplassen først hvis du vil være spilleder.'))
            return party, form
        from .computer_seats import changed_notice, computer_enabled
        from . import battles
        computer_before, battles_before = computer_enabled(party), battles.battles_enabled(party)
        for field in SETTINGS_FIELDS:
            setattr(party, field, form.cleaned_data[field])
        party.registration_deadline = form.cleaned_data["registration_deadline"]
        party.rules = deepcopy(form.cleaned_data["rules"])
        if party.access == "open":
            party.password_hash = ""
        elif form.cleaned_data.get("party_password"):
            party.password_hash = make_password(form.cleaned_data["party_password"])
        party.save(update_fields=[*SETTINGS_FIELDS, "registration_deadline", "password_hash", "rules", "updated_at"])
        if joined and computer_enabled(party) != computer_before:
            # People joined on other terms; nobody should find out at the start.
            post_party_notice(party, "computer", changed_notice(computer_enabled(party)))
        if joined and battles.battles_enabled(party) != battles_before:
            post_party_notice(party, "battles", battles.changed_notice(battles.battles_enabled(party)))
        return party, None


def cancel_party(party_id, user):
    with transaction.atomic():
        party = _write_lock(party_id)
        if party.owner_id != user.pk:
            raise PermissionError(gettext('Bare arrangøren kan avlyse partiet.'))
        if party.status != "waiting":
            raise ValueError(gettext('Bare et ventende parti kan avlyses her.'))
        party.status = "cancelled"
        party.save(update_fields=["status", "updated_at"])
        from .social_service import expire_party_invitations
        expire_party_invitations(party)
        from .chat_service import update_chat_lifecycle
        update_chat_lifecycle(party)


def adaptation_details(party, setup, participants=None):
    if party.status != "waiting":
        raise ValueError(gettext('Startoppsettet kan bare tilpasses før partiet starter.'))
    if setup.owner_id != party.owner_id or setup.map_rules != party.map_snapshot:
        raise ValueError(gettext('Velg ditt eget startoppsett på nøyaktig samme låste kartversjon.'))
    current_rules = party_rules(party)
    player_units = current_rules["start_units"]["mode"] == "players"
    normalized = _validate_party_setup(setup.setup_data, party.map_snapshot, player_units=player_units)
    participants = list(participants if participants is not None else party.participants.all())
    ids = {nation["id"] for nation in normalized["nations"]}
    occupied = {participant.nation for participant in participants if participant.nation}
    if not occupied.issubset(ids):
        raise ValueError(gettext('Oppsettet fjerner et land som allerede har en deltaker. Be deltakeren forlate partiet først, eller behold landets ID i kopien.'))
    if len(ids) < len(participants):
        raise ValueError(gettext('Det nye oppsettet har færre spillerplasser enn påmeldte deltakere.'))
    old = {nation["id"]: nation for nation in party.setup_snapshot.get("nations", [])}
    new = {nation["id"]: nation for nation in normalized["nations"]}
    effective = deepcopy(current_rules)
    defaults = default_rules(party.map_snapshot, normalized)["start_units"]["nations"]
    effective["start_units"]["nations"] = {nation: deepcopy(current_rules["start_units"]["nations"].get(nation, config)) for nation, config in defaults.items()}
    validate_rules(effective, party.map_snapshot, normalized)
    if player_units:
        candidate = SimpleNamespace(map_snapshot=party.map_snapshot, setup_snapshot=normalized,
                                    rules=effective, victory_sc=party.victory_sc)
        for nation_id, selected in party.start_selections.items():
            try:
                validate_start_selection(candidate, nation_id, selected)
            except ValueError as error:
                label = old.get(nation_id, {}).get("name", gettext('Et land'))
                raise ValueError((gettext('%(label)s har lagrede startenheter som ikke passer det nye startoppsettet: %(error)s Spilleren må endre valget, eller forlate partiet før oppsettet tilpasses og melde seg på igjen etterpå.') % {'label': label, 'error': error})) from error
    return {"data": normalized,
            "rules": export_setup(normalized, party.map_snapshot, setup_id=str(setup.pk), require_ready=not player_units),
            "party_rules": effective,
            "removed": [nation["name"] for key, nation in old.items() if key not in new],
            "added": [nation["name"] for key, nation in new.items() if key not in old],
            "player_count": len(new), "participant_count": len(participants),
            "changed": normalized != party.setup_snapshot}


def adapt_party(party_id, user, setup_id, *, party_revision, setup_revision):
    with transaction.atomic():
        party = _write_lock(party_id)
        if party.owner_id != user.pk:
            raise PermissionError(gettext('Bare arrangøren kan tilpasse oppsettet.'))
        if party.admission_revision != party_revision + 1:
            raise ValueError(gettext('Påmelding eller innstillinger er endret etter forhåndsvisningen. Forhåndsvis på nytt.'))
        setup = StartSetup.objects.select_for_update().get(pk=setup_id, owner=user)
        if setup.revision != setup_revision:
            raise ValueError(gettext('Startoppsettet er endret etter forhåndsvisningen. Forhåndsvis på nytt.'))
        details = adaptation_details(party, setup)
        from .engine_runtime import initialize_position
        initialize_position(party.map_snapshot, details["rules"])
        party.setup_name = setup.name
        party.setup_snapshot = deepcopy(details["data"])
        party.setup_rules = deepcopy(details["rules"])
        party.rules = deepcopy(details["party_rules"])
        party.save(update_fields=["setup_name", "setup_snapshot", "setup_rules", "rules", "updated_at"])
        return party


def _test_nations(party):
    return set(party.test_seats.values_list("nation", flat=True)) if party.is_test and hasattr(party, "test_seats") else set()


def _unfilled_action(party, *, automatic, confirmed, now=None):
    """What happens to free seats in this start: "wait" (it cannot start yet),
    "neutralize", or "computer" (home/computer_seats.py)."""
    from .computer_seats import computer_enabled
    if not (_deadline_start(party, now) if automatic else confirmed):
        return "wait"
    if computer_enabled(party):
        return "computer"
    return party_rules(party)["auto"]["unfilled"] if automatic else "neutralize"


def start_problem(party, participants=None, *, automatic=False, neutralize_unfilled=False, now=None):
    """Why the party cannot start, or "". ``neutralize_unfilled`` means that the
    organiser has confirmed a start with free seats."""
    if party.status != "waiting":
        return gettext('Partiet venter ikke på start.')
    participants = list(participants if participants is not None else party.participants.all())
    nations = nation_rows(party.setup_snapshot)
    count = len(participants) + len(_test_nations(party))
    auto = party_rules(party)["auto"]
    unfilled = _unfilled_action(party, automatic=automatic, confirmed=neutralize_unfilled, now=now) != "wait"
    if count > len(nations) or (count != len(nations) and not unfilled):
        return (gettext('Alle %(value1)s spillerplassene må være fylt. Nå er %(count)s påmeldt.') % {'value1': len(nations), 'count': count})
    minimum = auto["minimum"] if automatic else 2
    if unfilled and count < minimum:
        return (gettext('Minst %(minimum)s deltakere kreves; nå er %(count)s påmeldt.') % {'minimum': minimum, 'count': count})
    if party.assignment == "choose":
        assigned = {item.nation for item in participants} | _test_nations(party)
        available = {nation["id"] for nation in nations}
        if len(assigned) != count or not assigned.issubset(available) or (not unfilled and assigned != available):
            return gettext('Landfordelingen må avklares før start.')
    return ""


def _deadline_start(party, now=None):
    """Whether the start at the registration deadline applies now."""
    return "at" in start_triggers(party) and party.registration_deadline <= (now or timezone.now())


def organizer_start_problem(party):
    """Why the organiser may not start this party by hand, or ""."""
    if "manual" in start_triggers(party):
        return ""
    return gettext('Du har valgt at partiet bare starter automatisk. Kryss av for «Når arrangøren starter det» i innstillingene hvis du vil starte det selv.')


def _neutralized_setup(party, occupied):
    data = deepcopy(party.setup_snapshot)
    removed = [n["id"] for n in data["nations"] if n["id"] not in occupied]
    data["nations"] = [n for n in data["nations"] if n["id"] in occupied]
    for field in ("territories", "supply_centers"):
        data[field] = {region: nation for region, nation in data[field].items() if nation in occupied}
    # A shared home centre stays with the countries that are left.
    set_homes(data, {region: [nation for nation in home_nations(data, region) if nation in occupied] for region in data["homes"]})
    data["units"] = [unit for unit in data["units"] if unit["nation"] in occupied]
    return data, removed


def start_party(party_id, user=None, *, automatic=False, neutralize_unfilled=False, expected_revision=None, now=None):
    with transaction.atomic():
        party = _write_lock(party_id)
        from .gameplay import is_practice
        practice = is_practice(party) and user is not None and party.owner_id == user.pk
        test_admin = party.is_test and not is_practice(party) and user is not None and user.is_active and user.is_staff
        if party.is_test and not (test_admin or practice):
            raise PermissionError(gettext('Bare administrator kan starte et testparti.'))
        if not automatic and not test_admin and (user is None or party.owner_id != user.pk):
            raise PermissionError(gettext('Bare arrangøren kan starte partiet.'))
        if party.status != "waiting":
            raise ValueError(gettext('Partiet venter ikke på start.'))
        if not automatic and not test_admin and organizer_start_problem(party):
            raise ValueError(organizer_start_problem(party))
        if not automatic and expected_revision is not None and (type(expected_revision) is not int or party.admission_revision != expected_revision + 1):
            raise ValueError(gettext('Påmelding eller innstillinger er endret. Kontroller lobbyen og bekreft starten på nytt.'))
        now = now or timezone.now()
        if automatic:
            triggers = start_triggers(party)
            if not triggers & {"full", "at"}:
                raise ValueError(gettext('Automatisk start er ikke valgt.'))
            if "full" not in triggers and party.registration_deadline > now:
                raise ValueError(gettext('Starttidspunktet er ikke nådd.'))
        participants = list(party.participants.all().order_by("id"))
        partial = len(participants) + len(_test_nations(party)) < len(nation_rows(party.setup_snapshot))
        if not automatic and partial and neutralize_unfilled and expected_revision is None:
            raise ValueError(gettext('Last inn lobbyen og bekreft hva som skal skje med de ubesatte landene før start.'))
        problem = start_problem(party, participants, automatic=automatic, neutralize_unfilled=neutralize_unfilled, now=now)
        if problem:
            raise ValueError(problem)
        # Validate snapshots, not the source templates that may have changed.
        player_units = party_rules(party)["start_units"]["mode"] == "players"
        _validate_party_setup(party.setup_snapshot, party.map_snapshot, player_units=player_units)
        if party.assignment == "random":
            nations = [nation["id"] for nation in nation_rows(party.setup_snapshot) if nation["id"] not in _test_nations(party)]
            secrets.SystemRandom().shuffle(nations)
            for participant, nation in zip(participants, nations):
                participant.nation = nation
                participant.save(update_fields=["nation"])
        removed = []
        unfilled = _unfilled_action(party, automatic=automatic, confirmed=partial and neutralize_unfilled, now=now)
        # Country names for the public event; the removed list holds IDs.
        country_names = {nation["id"]: nation.get("name") or nation["id"] for nation in party.setup_snapshot.get("nations", [])}
        if unfilled == "neutralize":
            occupied = {participant.nation for participant in participants} | _test_nations(party)
            data, removed = _neutralized_setup(party, occupied)
            # No source object is changed. Revalidate the exact effective snapshot.
            _validate_party_setup(data, party.map_snapshot, player_units=player_units)
            candidate_rules = party_rules(party)
            candidate_rules["start_units"]["nations"] = {n: config for n, config in candidate_rules["start_units"]["nations"].items() if n in occupied}
            # This threshold controls automatic admission, not a manual start.
            # Keep the effective running rules valid after reducing the nations.
            candidate_rules["auto"]["minimum"] = min(candidate_rules["auto"]["minimum"], len(data["nations"]))
            validate_rules(candidate_rules, party.map_snapshot, data)
            party.setup_snapshot = data
            party.setup_rules = export_setup(data, party.map_snapshot, setup_id=party.setup_rules["id"], require_ready=not player_units)
            party.rules = candidate_rules
            party.start_selections = {nation: deepcopy(selected) for nation, selected in party.start_selections.items() if nation in occupied}
        rules = party_rules(party)
        if rules["computer"]["enabled"]:
            # Frozen now; an empty list when every country has a player.
            taken = {participant.nation for participant in participants} | _test_nations(party)
            rules["computer"]["nations"] = [nation["id"] for nation in nation_rows(party.setup_snapshot) if nation["id"] not in taken]
        validate_rules(rules, party.map_snapshot, party.setup_snapshot)
        # Freeze the normalized source places before player-selected starts
        # clear the template units. Existing running parties keep their rules.
        party.rules = deepcopy(rules)
        validated_choices = {}
        from .computer_seats import computer_nations, start_notice, start_units_or_default
        if rules["start_units"]["mode"] == "players" and computer_nations(party):
            party.start_selections = {**deepcopy(party.start_selections), **start_units_or_default(party)}
        if rules["start_units"]["mode"] == "players":
            labels = {nation["id"]: nation["name"] for nation in party.setup_snapshot["nations"]}
            for nation, selected in party.start_selections.items():
                try:
                    validated_choices[nation] = validate_start_selection(party, nation, selected)
                except ValueError as error:
                    label = labels.get(nation, gettext('Et land'))
                    raise ValueError((gettext('%(label)s har lagrede startenheter som ikke passer startoppsettet: %(error)s Oppdater valget i lobbyen før partiet starter.') % {'label': label, 'error': error})) from error
        from .engine_runtime import initialize_position
        if rules["start_units"]["mode"] == "players":
            party.setup_snapshot = deepcopy(party.setup_snapshot)
            party.setup_snapshot["units"] = []
            party.setup_rules = deepcopy(party.setup_rules)
            party.setup_rules["units"] = []
            party.position_data = {"phase": {"year": 1901, "season": "Spring", "type": "StartUnits"}, "units": {},
                                   "supply_centers": deepcopy(party.setup_rules["supply_centers"])}
            party.phase_deadline = now + phase_duration(party, "StartUnits")
        else:
            party.position_data = initialize_position(party.map_snapshot, party.setup_rules)
            party.phase_deadline = now + phase_duration(party, "Movement")
        party.status = "running"
        party.started_at = now
        party.territories = deepcopy(party.setup_snapshot.get("territories", {}))
        log_event(party, "started", now, automatic=automatic, neutralized_nations=removed)
        party.save(update_fields=["position_data", "status", "started_at", "phase_deadline", "setup_snapshot", "setup_rules", "rules", "start_selections", "territories", "result", "updated_at"])
        from .social_service import expire_party_invitations
        expire_party_invitations(party, now=now)
        if rules["start_units"]["mode"] == "players" and set(party.setup_rules["nations"]).issubset(validated_choices):
            # All players already confirmed valid placements before starting.
            # Reuse the existing transition; do not ask them to submit again.
            resolve_start_units(party, now=now)
        from .models import PartyEvent
        PartyEvent.objects.create(party=party, kind="start", message=gettext_noop('Automatisk start') if automatic else gettext_noop('Manuell start'))
        if removed:
            PartyEvent.objects.create(party=party, kind="neutralized", message=gettext_noop('Ubesatte land gjort nøytrale: ') + ", ".join(country_names.get(nation, nation) for nation in removed))
        if computer_nations(party):
            post_party_notice(party, "computer", start_notice(party), now=now)
        return party


def submit_start_units(party_id, user, nation, units, *, allow_test_admin=False, expected_phase=None):
    with transaction.atomic():
        party = _write_lock(party_id)
        if expected_phase is not None:
            from .gameplay import phase_key
            if expected_phase != phase_key(party):
                raise ValueError(gettext('Fasen er endret. Last inn oppstartsfasen på nytt før du bekrefter enhetene.'))
        from .gameplay import controls_nation, is_practice
        practice = is_practice(party)
        test_admin = allow_test_admin and party.is_test and not practice and user.is_active and user.is_staff
        if test_admin and not party.test_seats.filter(nation=nation, surrendered_at__isnull=True).exists():
            raise PermissionError(gettext('Velg en aktiv testplass som ikke har overgitt seg.'))
        if not test_admin and (party.is_test and not practice or not controls_nation(party, user, nation)):
            raise PermissionError(gettext('Du kan bare velge startenheter for ditt eget aktive land.'))
        if party.status == "waiting":
            if party_rules(party)["start_units"]["mode"] != "players":
                raise ValueError(gettext('Partiet bruker de forhåndsplasserte enhetene i startoppsettet.'))
            if not nation:
                raise ValueError(gettext('Landet tildeles tilfeldig ved start. Velg startenheter etter landtildelingen.'))
        elif party.status != "running" or party.position_data.get("phase", {}).get("type") != "StartUnits":
            raise ValueError(gettext('Valg av startenheter er ikke åpent.'))
        elif party.phase_deadline <= timezone.now():
            raise ValueError(gettext('Fristen for valg av startenheter er utløpt.'))
        selected = validate_start_selection(party, nation, units)
        if party.start_selections.get(nation) == selected:
            # Saving an unchanged choice must not undo a player's readiness.
            return party
        party.start_selections = deepcopy(party.start_selections)
        party.start_selections[nation] = selected
        from .gameplay import revoke_ready
        revoke_ready(party, nation)
        party.save(update_fields=["start_selections", "phase_meta", "updated_at"])
        return party


SURRENDER_FIELDS = ["status", "phase_deadline", "result", "start_selections", "phase_meta", "updated_at"]


def apply_surrender(party, participant, *, now, cause="player", **details):
    """One rule for every surrender: the player's own, automatic or forced.

    Call it under the party write lock and save SURRENDER_FIELDS afterwards.
    The player loses the right to give orders; the units stay and get the
    usual defaults (hold, disband an unordered retreat, no builds). Saved
    orders for the current phase are removed. Surrendered countries are never
    waited for: they are not asked to be ready, and when nobody active has
    anything left to do in the phase, it is handed to the worker at once.
    """
    if participant.surrendered_at is None:
        participant.surrendered_at = now
        participant.save(update_fields=["surrendered_at"])
        log_event(party, "surrender", now, nation=participant.nation, cause=cause, **details)
    from .gameplay import phase_key, release_waiting_phase, revoke_ready
    party.phase_orders.filter(phase_key=phase_key(party), nation=participant.nation).delete()
    party.start_selections = deepcopy(party.start_selections)
    party.start_selections.pop(participant.nation, None)
    revoke_ready(party, participant.nation)
    evaluate_victory(party, check_surrender=True, now=now)
    release_waiting_phase(party, now)
    # The country may now wait for a substitute (home/substitutes.py).
    from .substitutes import refresh
    refresh(party, now=now)


def post_party_notice(party, kind, text, *, now=None):
    """A public notice for everyone in the party: its event log and the
    common chat. ``text`` is a registered notice (system_messages), so each
    reader sees it in their own language."""
    from .models import PartyEvent
    from .chat_models import ChatConversation
    from .chat_service import _system
    PartyEvent.objects.create(party=party, kind=kind, message=text)
    common, _ = ChatConversation.objects.get_or_create(party=party, kind="common", defaults={"name": gettext('Felles partichat')})
    _system(common, text, now=now or timezone.now())


def surrender_causes(party):
    """Country -> how it surrendered: "player", "inactivity" or "administrator"."""
    causes = {}
    for event in (party.result or {}).get("events", []):
        if event.get("event") == "surrender" and event.get("nation"):
            causes[event["nation"]] = event.get("cause") or "player"
    return causes


def surrender_party(party_id, user):
    with transaction.atomic():
        party = _write_lock(party_id)
        if party.status != "running" or party.is_test:
            raise ValueError(gettext('Du kan bare overgi deg i et pågående vanlig parti.'))
        participant = party.participants.filter(user=user).first()
        if not participant:
            raise PermissionError(gettext('Du deltar ikke i dette partiet.'))
        apply_surrender(party, participant, now=timezone.now())
        party.save(update_fields=SURRENDER_FIELDS)
        return party


def tick_auto_starts(*, now=None):
    """Real worker entry point; SQL write lock serializes admission and startup."""
    import logging
    now = now or timezone.now()
    started, errors = 0, []
    # Every ten seconds, for every waiting party: start_party reads the locked map itself.
    waiting = Party.objects.filter(status="waiting", is_test=False).exclude(start_mode="manual")
    for party in waiting.defer("map_snapshot", "geometry_snapshot"):
        try:
            if "full" not in start_triggers(party) and party.registration_deadline > now:
                continue
            if start_problem(party, automatic=True, now=now):
                continue
            start_party(party.pk, automatic=True, now=now)
        except OperationalError:
            # A competing admission/start transaction will finish first. Retry
            # on the next tick rather than treating SQLite contention as failure.
            continue
        except Exception as error:
            if not Party.objects.filter(pk=party.pk, status="waiting").exists():
                continue
            logging.getLogger(__name__).exception(gettext('Automatisk start feilet for parti %s'), party.pk)
            from .models import PartyEvent
            PartyEvent.objects.create(party=party, kind="start_error", message=str(error)[:1500])
            errors.append({"party": str(party.pk), "error": str(error)})
        else:
            logging.getLogger(__name__).info(gettext('Automatisk startet parti %s'), party.pk)
            started += 1
    return {"started": started, "errors": errors}
