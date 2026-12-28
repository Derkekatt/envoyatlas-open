"""What the bot does when someone uses it on Discord (8 December 2026).

Discord sends each slash command, button click and menu choice to
/discord/interactions/ (signed; see discord_views.py). ``handle`` answers
within Discord's three seconds. Quick things (orders, joining) are answered
at once with the updated message. Slow things (map pictures, new channels)
are answered with "thinking…" and finished by the game worker
(discord_jobs.py), which then edits the answer.

The person who clicked is always taken from the signed interaction, and their
EnvoyAtlas account from the link to it. Nothing in a button decides who is
acting or for which country.
"""
from datetime import timedelta
import logging

from django.db import transaction
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from . import discord_api as api
from . import discord_ui as ui
from .discord_accounts import (account_for, can_unlink, create_account, discord_user, login_allowed, make_code,
                               problem_for, unlink)
from .discord_models import DiscordGame, DiscordGuild, DiscordPressChannel, DiscordSeat

logger = logging.getLogger(__name__)

ACTIONS_PER_MINUTE = 40
GAMES_PER_SERVER = 10
PRESS_CHANNELS_PER_PLAYER = 6
# Minutes per movement phase that /game new offers; retreats and builds get a
# quarter of that (at least 5 minutes, at most a day).
PHASE_MINUTES = (15, 60, 720, 1440, 2880, 4320)
ORDER_ACTIONS = {"o", "u", "k", "t", "su", "st", "cu", "ct", "x", "r"}


class Context:
    def __init__(self, payload):
        self.payload = payload
        self.person = discord_user(payload)
        self.guild_id = str(payload.get("guild_id") or "")
        self.channel_id = str(payload.get("channel_id") or (payload.get("channel") or {}).get("id") or "")
        self.permissions = int((payload.get("member") or {}).get("permissions") or 0)
        self.app_permissions = int(payload.get("app_permissions") or 0)
        self.token = str(payload.get("token") or "")
        self.language = ui.language_for(payload.get("locale"))
        self.account = account_for(self.person["id"]) if self.person["id"] else None
        self.user = self.account.user if self.account else None
        self.message = payload.get("message") or {}


class NeedAccount(Exception):
    pass


def handle(payload):
    """The answer to one interaction, as the JSON Discord expects."""
    kind = payload.get("type")
    if kind == 1:
        return {"type": 1}
    context = Context(payload)
    with translation.override(context.language):
        if kind == 4:
            return _autocomplete(context)
        if not context.person["id"]:
            return ui.reply(gettext("Discord sendte ingen bruker."))
        from .account_security import consume_limit
        if not consume_limit("discord:user", context.person["id"], limit=ACTIONS_PER_MINUTE, seconds=60):
            return ui.reply(gettext("Du trykker for raskt. Vent litt og prøv igjen."))
        try:
            if kind == 2:
                return _command(context)
            if kind == 3:
                return _component(context)
        except NeedAccount:
            return welcome(context)
        except (ValueError, PermissionError) as error:
            return ui.reply("⚠️ " + str(error))
        except Exception:
            logger.exception("Discord interaction failed")
            return ui.reply(gettext("Noe gikk galt. Prøv igjen om litt."))
    return ui.reply(gettext("Ukjent handling."))


def _require_user(context):
    if not context.user:
        raise NeedAccount()
    problem = problem_for(context.user)
    if problem:
        raise PermissionError(problem)
    return context.user


# Accounts ---------------------------------------------------------------------

def welcome(context, *, update=False):
    text = gettext("Du trenger en EnvoyAtlas-konto for å spille. Lag en med ett trykk her, eller koble til kontoen du allerede har på nettsiden.")
    link = make_code(context.person, "link", guild_id=context.guild_id)
    return ui.reply(text, update=update, components=[ui.row(
        ui.button(gettext("Lag konto"), "ea:acct:new", style=ui.PRIMARY),
        ui.button(gettext("Koble til kontoen jeg har"), url=link))])


def _terms(context):
    text = gettext("Ved å lage konto bekrefter du at du er minst %(age)s år, at du godtar brukervilkårene og at du har lest personvernerklæringen. "
                   "EnvoyAtlas lagrer Discord-ID-en og brukernavnet ditt for å koble Discord til kontoen.") % {"age": _minimum_age()}
    return ui.reply(text, update=True, components=[ui.row(
        ui.button(gettext("Jeg godtar – lag konto"), "ea:acct:create", style=ui.SUCCESS),
        ui.button(gettext("Brukervilkår"), url=ui.site(reverse("info_terms"))),
        ui.button(gettext("Personvern"), url=ui.site(reverse("info_privacy"))))])


def _minimum_age():
    from django.conf import settings
    return settings.ACCOUNT_MINIMUM_AGE


def account_message(context, *, note="", update=False):
    if not context.account:
        return welcome(context, update=update)
    user, account = context.user, context.account
    lines = [note, ""] if note else []
    lines.append(gettext("Discord er koblet til EnvoyAtlas-kontoen **%(name)s**.") % {"name": user.get_username()})
    lines.append(gettext("Varsler som direktemelding: %(state)s") % {
        "state": gettext("på") if account.direct_messages else gettext("av")})
    if account.created_from_discord and not user.has_usable_password():
        lines.append(gettext("Kontoen ble laget fra Discord og har ikke passord. Knappen under åpner nettsiden innlogget i ti minutter."))
    site = (ui.button(gettext("Åpne kontoen på nettsiden"), url=make_code(context.person, "login"))
            if login_allowed(user) else ui.button(gettext("Åpne nettsiden"), url=ui.site(reverse("account"))))
    buttons = [ui.button(gettext("Slå av direktemeldinger") if account.direct_messages else gettext("Slå på direktemeldinger"), "ea:acct:dm")]
    if can_unlink(user):
        buttons.append(ui.button(gettext("Koble fra Discord"), "ea:acct:unlink"))
    elif account.created_from_discord:
        buttons.append(ui.button(gettext("Slett kontoen"), "ea:acct:delete", style=ui.DANGER))
    return ui.reply("\n".join(lines), update=update, components=[ui.row(site, ui.button(
        gettext("Velg varsler"), url=ui.site(reverse("account_notifications")))), ui.row(*buttons)])


def _account_component(context, step):
    if step == "show":
        return account_message(context, update=True)
    if step == "new":
        if context.account:
            return account_message(context, update=True)
        return _terms(context)
    if step == "create":
        if context.account:
            return account_message(context, update=True)
        account = create_account(context.person)
        context.account, context.user = account, account.user
        return account_message(context, update=True, note="✅ " + gettext("Kontoen er laget. Velkommen til EnvoyAtlas!"))
    if not context.account:
        return welcome(context, update=True)
    if step == "dm":
        context.account.direct_messages = not context.account.direct_messages
        context.account.save(update_fields=["direct_messages"])
        return account_message(context, update=True)
    if step == "unlink":
        unlink(context.user)
        context.account = context.user = None
        return ui.reply("✅ " + gettext("Discord er koblet fra kontoen."), update=True)
    if step == "delete":
        return ui.reply(gettext("Vil du slette EnvoyAtlas-kontoen **%(name)s** for godt? Partier du har spilt, beholdes for de andre, men viser «Slettet bruker». Det kan ikke angres.")
                        % {"name": context.user.get_username()}, update=True,
                        components=[ui.row(ui.button(gettext("Slett kontoen for godt"), "ea:acct:erase", style=ui.DANGER),
                                           ui.button(gettext("Avbryt"), "ea:acct:show"))])
    if step == "erase":
        from .account_deletion import delete_account, deletion_blockers
        if not context.account.created_from_discord or context.user.has_usable_password():
            raise PermissionError(gettext("Denne kontoen slettes på nettsiden."))
        blockers = deletion_blockers(context.user)
        if blockers:
            return ui.reply(gettext("Gjør dette først:") + "\n" + "\n".join("• " + item["text"] for item in blockers), update=True)
        delete_account(context.user)
        return ui.reply("✅ " + gettext("Kontoen er slettet. Takk for at du spilte EnvoyAtlas."), update=True)
    return account_message(context, update=True)


# Commands --------------------------------------------------------------------

def _options(data):
    sub = (data.get("options") or [{}])[0]
    return sub.get("name", ""), {item["name"]: item.get("value") for item in sub.get("options") or []}


def _command(context):
    data = context.payload.get("data") or {}
    group = data.get("name")
    name, options = _options(data)
    if not context.guild_id:
        return ui.reply(gettext("Bruk kommandoene på en Discord-server der EnvoyAtlas er lagt til."))
    if group == "envoyatlas":
        if name == "setup":
            return _setup(context, options)
        if name == "account":
            return account_message(context)
        return _help(context)
    if group == "game":
        handler = {"new": _new_game, "start": _start_command, "orders": _orders_command, "map": _map_command,
                   "status": _status_command, "talk": _talk_command, "invite": _invite_command}.get(name)
        if handler:
            return handler(context, options)
    return ui.reply(gettext("Ukjent kommando."))


def _help(context):
    lines = [gettext("**EnvoyAtlas på Discord** – vanlig Diplomacy, med kart, ordre og varsler her på serveren."), "",
             gettext("`/game new` lager et parti. Påmeldingen skjer i lobbykanalen: velg land der."),
             gettext("Når alle land har en spiller, starter partiet. Da får partiet egne kanaler: kart, felles chat, talekanal og en privat ordrekanal for hver spiller."),
             gettext("`/game orders` viser ordrepanelet ditt. `/game map` viser kartet. `/game talk` lager en privat samtale med andre spillere (tekst og tale)."),
             gettext("`/envoyatlas account` viser kontoen din og varsler. Administratorer setter opp serveren med `/envoyatlas setup`."), "",
             gettext("Serveradministratorer på Discord kan se alle kanaler, også de private. Spill med folk du stoler på.")]
    return ui.reply("\n".join(lines), components=[ui.row(
        ui.button(gettext("Slik spiller du"), url=ui.site(reverse("info_getting_started"))),
        ui.button(gettext("Legg boten til en server"), url=api.install_url()))])


def _setup(context, options):
    if not context.permissions & (api.MANAGE_GUILD | api.ADMINISTRATOR):
        raise PermissionError(gettext("Bare de som kan administrere serveren, kan sette opp EnvoyAtlas."))
    needed = api.MANAGE_CHANNELS | api.MANAGE_ROLES | api.VIEW_CHANNEL | api.SEND_MESSAGES
    if context.app_permissions and (context.app_permissions & needed) != needed and not context.app_permissions & api.ADMINISTRATOR:
        return ui.reply(gettext("Boten mangler tillatelser (kanaler, roller eller meldinger). Legg den til på nytt med lenken under."),
                        components=[ui.row(ui.button(gettext("Legg til boten igjen"), url=api.install_url()))])
    language = options.get("language") if options.get("language") in {"nb", "en-gb"} else context.language
    guild, _ = DiscordGuild.objects.update_or_create(guild_id=context.guild_id, defaults={
        "language": language, "set_up_by": context.person["id"]})
    from .discord_jobs import enqueue
    enqueue("setup_guild", {"guild": guild.pk, "token": context.token, "language": context.language})
    return ui.deferred()


def _setup_for(context):
    guild = DiscordGuild.objects.filter(guild_id=context.guild_id).first()
    if not guild or not guild.lobby_channel_id:
        raise ValueError(gettext("En administrator må først sette opp EnvoyAtlas på serveren med /envoyatlas setup."))
    return guild


def _new_game(context, options):
    from .catalog import available_setups, published_setup_view
    from .models import PartyDraft, StartSetup
    from .party_forms import PartySettingsForm
    from .party_service import open_registration, save_draft_settings
    from .party_rules import default_rules
    guild = _setup_for(context)
    user = _require_user(context)
    if DiscordGame.objects.filter(guild=guild, party__status__in=["waiting", "running"]).count() >= GAMES_PER_SERVER:
        raise ValueError(gettext("Serveren har allerede %(count)s partier på gang. Vent til et er ferdig.") % {"count": GAMES_PER_SERVER})
    if DiscordGame.objects.filter(guild=guild, party__owner=user, party__status="waiting").exists():
        raise ValueError(gettext("Du har allerede et parti som venter på spillere på denne serveren."))
    setup = available_setups(user).filter(pk=options.get("setup")).first() if _uuid(options.get("setup")) else None
    if setup is None:
        setup = StartSetup.objects.filter(is_builtin=True, archived_at__isnull=True).order_by("name").first()
        if setup is None or options.get("setup"):
            raise ValueError(gettext("Velg et startoppsett fra listen."))
    view = published_setup_view(user, setup)
    minutes = options.get("time") if options.get("time") in PHASE_MINUTES else 1440
    other = max(5, min(1440, minutes // 4))
    name = " ".join(str(options.get("name") or "").split())[:100] or gettext("Diplomacy på Discord")
    data = {"name": name, "description": gettext("Spilles på Discord."), "access": "open",
            "assignment": "random" if options.get("countries") == "random" else "choose",
            "movement_duration": minutes, "movement_unit": "minutes", "retreat_duration": other, "retreat_unit": "minutes",
            "build_duration": other, "build_unit": "minutes", "early_finish": True, "start_mode": "full",
            "registration_deadline": timezone.localtime(timezone.now() + timedelta(days=14)).replace(second=0, microsecond=0),
            # Surrender ends the game for the last player, as on the website.
            "rules_version": "1", "victory_sc_enabled": True, "victory_surrender": True,
            "victory_sc_target": default_rules(view.map_rules, view.setup_data)["victory"]["sc"]}
    form = PartySettingsForm(data, board=view.map_rules, setup=view.setup_data)
    if not form.is_valid():
        raise ValueError(next(iter(error for errors in form.errors.values() for error in errors)))
    with transaction.atomic():
        draft = PartyDraft.objects.create(owner=user, map_template=setup.map_template, setup=setup, step=3)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        party = open_registration(draft.pk, user)
        game = DiscordGame.objects.create(party=party, guild=guild, lobby_channel_id=guild.lobby_channel_id,
                                          created_by=context.person["id"])
    from .discord_jobs import enqueue
    enqueue("lobby", {"game": game.pk})
    return ui.reply(gettext("«%(name)s» er laget. Påmeldingen er åpen i <#%(channel)s>: velg land der. Partiet starter når alle land har en spiller.")
                    % {"name": party.name, "channel": guild.lobby_channel_id})


def _uuid(value):
    import uuid
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


def _game(context, game_id):
    game = DiscordGame.objects.select_related("party", "guild").filter(pk=game_id if str(game_id).isdecimal() else 0,
                                                                        guild__guild_id=context.guild_id).first()
    if not game:
        raise ValueError(gettext("Fant ikke partiet. Det kan være slettet."))
    return game


def _game_here(context, *, statuses=("running",)):
    """The game this channel belongs to, or the user's only game here."""
    seat = DiscordSeat.objects.select_related("game__party", "game__guild").filter(
        channel_id=context.channel_id, game__guild__guild_id=context.guild_id).first()
    if seat:
        return seat.game
    game = DiscordGame.objects.select_related("party", "guild").filter(guild__guild_id=context.guild_id).filter(
        _channel_q(context.channel_id)).first()
    if game:
        return game
    press = DiscordPressChannel.objects.select_related("game__party", "game__guild").filter(
        channel_id=context.channel_id, game__guild__guild_id=context.guild_id).first()
    if press:
        return press.game
    if context.user:
        mine = list(DiscordGame.objects.select_related("party", "guild").filter(
            guild__guild_id=context.guild_id, party__status__in=statuses, party__participants__user=context.user).distinct()[:2])
        if len(mine) == 1:
            return mine[0]
    raise ValueError(gettext("Bruk kommandoen i en av partiets kanaler."))


def _channel_q(channel_id):
    from django.db.models import Q
    return Q(map_channel_id=channel_id) | Q(public_channel_id=channel_id) | Q(voice_channel_id=channel_id)


def _seat(game, user):
    seat = game.party.participants.filter(user=user, surrendered_at__isnull=True).exclude(nation=None).exclude(nation="").first()
    if not seat:
        raise PermissionError(gettext("Du spiller ikke i dette partiet."))
    return seat.nation


def _start_command(context, options):
    user = _require_user(context)
    game = DiscordGame.objects.select_related("party", "guild").filter(
        guild__guild_id=context.guild_id, party__owner=user, party__status="waiting").first()
    if not game:
        raise ValueError(gettext("Du har ikke noe parti som venter på start her."))
    return _start(context, game, confirmed=False, update=False)


def _start(context, game, *, confirmed, update):
    from .game_master import is_game_master
    from .party_service import start_party, start_problem
    user = _require_user(context)
    party = game.party
    if party.owner_id != user.pk and not is_game_master(party, user):
        raise PermissionError(gettext("Bare arrangøren kan starte partiet."))
    problem = start_problem(party)
    count = party.participants.count()
    if problem and not confirmed:
        from .computer_seats import computer_enabled
        if count >= 2 and party.status == "waiting" and computer_enabled(party):
            return ui.reply(problem + "\n" + gettext("Vil du starte nå? Datamaskinen spiller landene uten spiller. Den gir ordre i hver runde, men skriver ikke i chatten."),
                            components=[ui.row(ui.button(gettext("Start med datamaskinen"), f"ea:start2:{game.pk}", style=ui.PRIMARY))])
        if count >= 2 and party.status == "waiting":
            return ui.reply(problem + "\n" + gettext("Vil du starte nå? Land uten spiller blir nøytrale: enhetene og hjemmesentrene deres fjernes."),
                            components=[ui.row(ui.button(gettext("Start uten de ledige landene"), f"ea:start2:{game.pk}", style=ui.DANGER))])
        raise ValueError(problem)
    # A start with free seats must name the version of the lobby it was confirmed for.
    start_party(party.pk, user, neutralize_unfilled=bool(problem), expected_revision=party.admission_revision if problem else None)
    from .discord_jobs import enqueue
    enqueue("lobby", {"game": game.pk})
    return ui.reply("✅ " + gettext("Partiet starter. Kanalene lages om noen sekunder."), update=update)


def _orders_command(context, options):
    user = _require_user(context)
    game = _game_here(context)
    from .discord_orders import panel
    return {"type": 4, "data": {**panel(game, game.party, _seat(game, user)), "flags": ui.EPHEMERAL}}


def _map_command(context, options):
    game = _game_here(context, statuses=("running", "finished"))
    return _map(context, game)


def _map(context, game):
    nation = ""
    if context.user and game.party.status == "running":
        seat = game.party.participants.filter(user=context.user, surrendered_at__isnull=True).exclude(nation=None).first()
        nation = seat.nation if seat else ""
    from .discord_jobs import enqueue
    enqueue("map", {"game": game.pk, "token": context.token, "nation": nation, "language": context.language})
    return ui.deferred()


def _status_command(context, options):
    from .discord_map import sc_counts
    from .gameplay import readiness
    from .play_screen import phase_label
    game = _game_here(context, statuses=("running", "finished", "waiting"))
    party = game.party
    lines = []
    if party.status == "running":
        lines.append(gettext("**Fase:** %(phase)s") % {"phase": phase_label(party.position_data.get("phase"))})
        if party.phase_deadline:
            lines.append(gettext("**Frist:** %(time)s (%(left)s)") % {"time": ui.timestamp(party.phase_deadline, "F"),
                                                                        "left": ui.timestamp(party.phase_deadline, "R")})
        state = readiness(party)
        lines.append(gettext("**Klare:** %(ready)s av %(total)s land") % {"ready": len(state["ready_nations"]), "total": len(state["required_nations"])})
    else:
        lines.append({"waiting": gettext("Partiet venter på spillere."), "finished": gettext("Partiet er ferdig.")}.get(party.status, ""))
    lines.append("")
    lines += [f"**{row['name']}**: {row['count']} SC" for row in sc_counts(party)]
    return ui.reply("", embeds=[ui.embed(party.name, "\n".join(lines), url=ui.site(reverse("party_lobby", args=[party.pk])))])


def _talk_command(context, options):
    user = _require_user(context)
    game = _game_here(context)
    _seat(game, user)
    if DiscordPressChannel.objects.filter(game=game, created_by=user).count() >= PRESS_CHANNELS_PER_PLAYER:
        raise ValueError(gettext("Du har laget %(count)s samtaler i dette partiet. Bruk en av dem.") % {"count": PRESS_CHANNELS_PER_PLAYER})
    from .discord_orders import nation_row
    others = [row for row in game.party.participants.filter(surrendered_at__isnull=True).exclude(nation=None).exclude(user=user)]
    options_list = [{"label": nation_row(game.party, row.nation).get("name", row.nation), "value": row.nation} for row in others]
    if not options_list:
        raise ValueError(gettext("Det er ingen andre spillere å snakke med."))
    return ui.reply(gettext("Hvem vil du snakke med? Dere får en privat tekstkanal og en talekanal som bare dere ser (og serverens administratorer)."),
                    components=[ui.select(f"ea:talk:{game.pk}", options_list, gettext("Velg land"), min_values=1,
                                          max_values=len(options_list))])


def _invite_command(context, options):
    user = _require_user(context)
    member = str(options.get("member") or "")
    if not member.isdecimal():
        raise ValueError(gettext("Velg et medlem av serveren."))
    games = list(DiscordGame.objects.select_related("party", "guild").filter(
        guild__guild_id=context.guild_id, party__status="waiting").filter(
        _involved_q(user)).distinct()[:2])
    if len(games) != 1:
        raise ValueError(gettext("Du må være arrangør eller spiller i ett parti som venter på spillere her."))
    from .discord_jobs import enqueue
    enqueue("invite", {"game": games[0].pk, "member": member, "inviter": context.person["id"]})
    return ui.reply("✅ " + gettext("Invitasjonen er sendt i lobbykanalen."))


def _involved_q(user):
    from django.db.models import Q
    return Q(party__owner=user) | Q(party__participants__user=user)


# Buttons and menus -------------------------------------------------------------

def _component(context):
    data = context.payload.get("data") or {}
    parts = str(data.get("custom_id") or "").split(":")
    values = [str(value) for value in data.get("values") or []]
    if len(parts) < 2 or parts[0] != "ea":
        return ui.reply(gettext("Ukjent knapp."))
    action, rest = parts[1], parts[2:]
    if action == "acct":
        return _account_component(context, rest[0] if rest else "show")
    game = _game(context, rest[0] if rest else "")
    if action in ORDER_ACTIONS:
        user = _require_user(context)
        nation = _seat(game, user)
        from .discord_orders import handle as order_click
        body = order_click(game, game.party, user, nation, action, rest[1:], values)
        own = (int(context.message.get("flags") or 0) & ui.EPHEMERAL) or DiscordSeat.objects.filter(
            game=game, user=user, channel_id=context.channel_id).exists()
        # Someone else's panel is never changed: the clicker gets their own.
        return {"type": 7, "data": body} if own else {"type": 4, "data": {**body, "flags": ui.EPHEMERAL}}
    if action == "m":
        return _map(context, game)
    if action == "join":
        from .party_service import join_party
        user = _require_user(context)
        join_party(game.party.pk, user, nation=values[0] if values else None, via_discord=True)
        return _lobby_update(context, game)
    if action == "leave":
        from .party_service import leave_party
        leave_party(game.party.pk, _require_user(context))
        return _lobby_update(context, game)
    if action == "start":
        return _start(context, game, confirmed=False, update=False)
    if action == "start2":
        return _start(context, game, confirmed=True, update=True)
    if action == "talk":
        user = _require_user(context)
        nation = _seat(game, user)
        chosen = [value for value in values if value != nation]
        from .discord_jobs import enqueue
        enqueue("press", {"game": game.pk, "nation": nation, "nations": chosen, "user": user.pk,
                          "token": context.token, "language": context.language})
        return ui.reply(gettext("Lager kanalene …"), update=True)
    return ui.reply(gettext("Ukjent knapp."))


def _lobby_update(context, game):
    from .discord_jobs import enqueue, lobby_message
    game.party.refresh_from_db()
    if context.message.get("id") and context.message.get("id") == game.lobby_message_id:
        with translation.override(game.guild.language):
            return {"type": 7, "data": lobby_message(game)}
    enqueue("lobby", {"game": game.pk})
    return ui.reply("✅ " + gettext("Lagret."))


# Autocomplete -----------------------------------------------------------------

def _autocomplete(context):
    # Discord asks again for every letter typed: names and numbers only, never the maps.
    from django.contrib.auth.models import AnonymousUser
    from .catalog import setup_choices, with_country_count
    user = context.user or AnonymousUser()
    data = context.payload.get("data") or {}
    _name, options = _options(data)
    typed = str(next((item.get("value") for item in ((data.get("options") or [{}])[0].get("options") or []) if item.get("focused")), "") or "")
    setups = with_country_count(user, setup_choices(user))
    if typed:
        setups = setups.filter(_name__icontains=typed[:50])
    choices = [{"name": f"{setup._name} ({gettext('%(count)s land') % {'count': setup._players}})"[:100], "value": str(setup.pk)}
               for setup in setups[:25]]
    return {"type": 8, "data": {"choices": choices}}
