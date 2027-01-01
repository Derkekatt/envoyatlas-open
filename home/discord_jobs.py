"""Discord work done by the game worker (8 December 2026).

Discord waits only three seconds for an answer, and posting pictures or
making channels can take longer. Such work goes into DiscordJob and the game
worker does it within a second or two (``wait`` checks every second).

``sync`` looks at the games themselves every round: a game that started gets
its channels, a new phase gets the results, the new map and a fresh order
panel for each player, and a finished game gets the final map. Each of these
happens once (the job key is unique), whatever made the phase move on.

Jobs remember their progress in ``data``, so a job that hits Discord's rate
limit halfway continues where it stopped instead of posting twice.
"""
from datetime import timedelta
import logging
import re
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext

from . import discord_api as api
from . import discord_ui as ui
from .discord_models import DiscordAccount, DiscordGame, DiscordGuild, DiscordJob, DiscordPressChannel, DiscordSeat

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
LEASE = timedelta(minutes=5)
KEEP = timedelta(days=7)


class Retry(Exception):
    def __init__(self, seconds=5):
        self.seconds = seconds
        super().__init__(f"retry in {seconds}s")


def enqueue(kind, data, *, key=None, delay=0):
    if kind not in HANDLERS:
        raise ValueError("unknown Discord job")
    try:
        with transaction.atomic():
            return DiscordJob.objects.create(kind=kind, data=data, key=key[:200] if key else None,
                                             run_after=timezone.now() + timedelta(seconds=delay))
    except IntegrityError:
        return None


def _later(job, seconds, error=""):
    if job.attempts >= MAX_ATTEMPTS:
        _finish(job, error or "gave up")
        return
    DiscordJob.objects.filter(pk=job.pk).update(
        run_after=timezone.now() + timedelta(seconds=min(max(float(seconds), 1), 600)), error=str(error)[:300])


def _finish(job, error=""):
    DiscordJob.objects.filter(pk=job.pk).update(done_at=timezone.now(), error=str(error)[:300])


def _progress(job):
    """Remember what is already done, in case the job must be tried again."""
    DiscordJob.objects.filter(pk=job.pk).update(data=job.data)


def run_due(now=None, *, budget=8.0, limit=10):
    """Do the jobs that are due; returns how many were tried."""
    if not api.enabled():
        return 0
    started, tried = time.monotonic(), 0
    now = now or timezone.now()
    for job in list(DiscordJob.objects.filter(done_at__isnull=True, run_after__lte=now).order_by("run_after", "pk")[:limit]):
        if time.monotonic() - started > budget:
            break
        # Claimed with a lease: a crash leaves the job for a later round.
        if not DiscordJob.objects.filter(pk=job.pk, done_at__isnull=True, run_after=job.run_after).update(
                run_after=now + LEASE, attempts=F("attempts") + 1):
            continue
        job.refresh_from_db()
        tried += 1
        try:
            HANDLERS[job.kind](job)
        except Retry as wait:
            _later(job, wait.seconds)
        except api.DiscordError as error:
            if error.status in {0, 429} or error.status >= 500:
                _later(job, error.retry_after or 5 * 2 ** job.attempts, str(error))
            else:
                # Missing access or a deleted channel: trying again will not help.
                logger.warning("Discord job %s stopped: %s", job.kind, error)
                _finish(job, str(error))
        except Exception as error:
            logger.exception("Discord job %s failed", job.kind)
            _later(job, 30 * job.attempts, type(error).__name__)
        else:
            _finish(job)
    return tried


def wait(seconds):
    """The worker's pause between rounds, doing Discord jobs every second."""
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        if api.enabled():
            try:
                run_due()
            except Exception:
                logger.exception("Discord jobs failed")
        time.sleep(min(1, max(0, end - time.monotonic())))


def tick(now=None):
    """One round for the game worker; never stops the games."""
    if not api.enabled():
        return
    now = now or timezone.now()
    try:
        sync(now)
    except Exception:
        logger.exception("Discord sync failed")
    if now.minute == 30 and now.second < 15:
        DiscordJob.objects.filter(done_at__lt=now - KEEP).delete()


def sync(now=None):
    from .gameplay import phase_key
    # Every round, for every game: without the locked map (see notifications._running).
    for game in (DiscordGame.objects.select_related("party").filter(finished_posted=False)
                 .defer("party__map_snapshot", "party__geometry_snapshot")):
        party = game.party
        if party.status == "running":
            if not game.map_channel_id:
                enqueue("channels", {"game": game.pk}, key=f"channels:{game.pk}")
                enqueue("lobby", {"game": game.pk}, key=f"lobby-started:{game.pk}")
            key = phase_key(party)
            if key != game.announced_phase:
                enqueue("phase", {"game": game.pk, "phase": key}, key=f"phase:{game.pk}:{key}")
                DiscordGame.objects.filter(pk=game.pk).update(announced_phase=key)
        elif party.status in {"finished", "cancelled"}:
            enqueue("finish", {"game": game.pk}, key=f"finish:{game.pk}")
            DiscordGame.objects.filter(pk=game.pk).update(finished_posted=True)


# Messages ---------------------------------------------------------------------

def _game(job):
    game = DiscordGame.objects.select_related("party", "guild").filter(pk=job.data.get("game")).first()
    if game is None:
        raise api.DiscordError(404, "game removed")
    return game


def _accounts(users):
    return dict(DiscordAccount.objects.filter(user__in=users).values_list("user_id", "discord_id"))


def _slug(text):
    return re.sub(r"[^\w-]+", "-", str(text).lower()).strip("-_")[:60] or "x"


def _language(user):
    from .notification_models import NotificationSettings
    row = NotificationSettings.objects.filter(user=user).first()
    return row.language if row else "nb"


def _picture(name, data):
    return [(name, data, "image/png")]


def _with_picture(body, name):
    return {**body, "attachments": [{"id": 0, "filename": name}]}


def lobby_message(game):
    """The registration message in the server's lobby channel."""
    from .party_rules import party_rules, shared_homes_text
    from .party_service import admission_nations
    from .party_timing import duration_labels
    from .profiles import public_profile
    party = game.party
    participants = list(party.participants.select_related("user"))
    accounts = _accounts([row.user for row in participants] + [party.owner])

    def who(user):
        return f"<@{accounts[user.pk]}>" if user.pk in accounts else public_profile(user, party=party)["display_name"]
    lines = []
    if party.assignment == "choose":
        by_nation = {row.nation: row for row in participants if row.nation}
        for nation in admission_nations(party):
            row = by_nation.get(nation["id"])
            lines.append(("🟢 " if row else "⚪ ") + f"**{nation['name']}** – " + (who(row.user) if row else gettext("ledig")))
    else:
        lines += [gettext("Landene fordeles tilfeldig ved start.")] + ["• " + who(row.user) for row in participants]
        lines.append(gettext("%(count)s av %(total)s plasser er tatt.") % {
            "count": len(participants), "total": len(party.setup_snapshot.get("nations", []))})
    from .computer_seats import computer_info
    computer = computer_info(party)
    if computer["key"] == "on":
        lines.append("🤖 " + gettext('Datamaskinen: %(computer)s') % {"computer": computer["label"]})
    from .battles import battles_info
    if battles_info(party)["on"]:
        lines.append("⚔️ " + battles_info(party)["label"])
    status = {"waiting": gettext("Påmeldingen er åpen. Partiet starter når alle land har en spiller."),
              "running": gettext("Partiet er i gang.") + (f" <#{game.map_channel_id}>" if game.map_channel_id else ""),
              "finished": gettext("Partiet er ferdig."), "cancelled": gettext("Partiet er avlyst.")}.get(party.status, "")
    timing = duration_labels(party)
    fields = [(gettext("Startoppsett"), f"{party.setup_name} ({party.map_name})", True),
              (gettext("Tid per fase"), gettext("Bevegelse %(movement)s, retrett og bygging %(other)s") % {
                  "movement": timing["movement"], "other": timing["retreat"]}, True),
              (gettext("Seier"), gettext("%(count)s forsyningssentre") % {"count": party.victory_sc}, True),
              (gettext("Arrangør"), who(party.owner), True)]
    shared = shared_homes_text(party, party_rules(party), separator="\n• ", room=700)
    if shared:
        fields.append((gettext("Delte hjemmesentre"), "• " + shared + "\n" + gettext(
            "Flere land har disse sentrene som hjemmesenter. Et land kan bare bygge der når det selv eier senteret og ingen står der."), False))
    lobby = ui.site(reverse("party_lobby", args=[party.pk]))
    body = ui.embed(party.name, status + "\n\n" + "\n".join(lines), colour_value=0x2C6E7F, url=lobby, fields=fields)
    components = []
    if party.status == "waiting":
        if party.assignment == "choose":
            free = [{"label": nation["name"], "value": nation["id"],
                     "description": gettext("%(sc)s SC, %(units)s enheter") % {"sc": nation["supply_centres"], "units": nation["units"]}}
                    for nation in admission_nations(party) if not nation["taken"]]
            if free:
                components.append(ui.select(f"ea:join:{game.pk}", free, gettext("Velg land og bli med")))
        components.append(ui.row(
            ui.button(gettext("Bli med"), f"ea:join:{game.pk}", style=ui.SUCCESS) if party.assignment != "choose" else None,
            ui.button(gettext("Forlat"), f"ea:leave:{game.pk}"),
            ui.button(gettext("Start"), f"ea:start:{game.pk}", style=ui.PRIMARY),
            ui.button(gettext("Se på nettsiden"), url=lobby)))
    else:
        components.append(ui.row(ui.button(gettext("Se på nettsiden"), url=lobby)))
    return ui.message("", embeds=[body], components=components)


def _results(game, party, record):
    """The orders of one processed phase with outcomes, and its picture."""
    from . import discord_map
    from .display_time import display_phase
    from .play_screen import phase_label, screen_data
    data = screen_data(party, None, record=record, stage="orders")
    orders = data.get("orders") or []
    if not orders:
        return
    by_nation = {}
    for row in orders:
        mark = "✅ " if row.get("succeeded") is True else "❌ " if row.get("succeeded") is False else "• "
        by_nation.setdefault(row.get("nation_id"), []).append(mark + str(row.get("text") or ""))
    embeds, total = [], 0
    for nation in party.setup_snapshot.get("nations", []):
        lines = by_nation.get(nation["id"])
        if not lines:
            continue
        text = "\n".join(lines)[:1000]
        if len(embeds) >= 10 or total + len(text) > 5000:
            break
        embeds.append(ui.embed(nation.get("name", nation["id"]), text, colour_value=ui.colour(nation.get("color"))))
        total += len(text) + len(nation.get("name", ""))
    label = phase_label(display_phase(party, record.before.get("phase", {})))
    picture = discord_map.render(party, record=record, stage="orders")
    api.send_message(game.map_channel_id, _with_picture(ui.message(gettext("**Resultat: %(phase)s**") % {"phase": label}, embeds=embeds),
                                                        "resultat.png"), files=_picture("resultat.png", picture))


def _post_results(game, party):
    from .fog import fog_active
    if fog_active(party):
        # Fog of war: the shared channel never gets orders or a full map.
        # Mark the phases as handled, so the end of the game does not post
        # every hidden phase at once.
        latest = party.phase_history.order_by("-pk").values_list("pk", flat=True).first()
        if latest and latest > game.posted_record:
            DiscordGame.objects.filter(pk=game.pk).update(posted_record=latest)
            game.posted_record = latest
        return
    for record in party.phase_history.filter(pk__gt=game.posted_record).order_by("pk"):
        _results(game, party, record)
        DiscordGame.objects.filter(pk=game.pk).update(posted_record=record.pk)
        game.posted_record = record.pk


def _close_panels(game, text):
    for seat in game.seats.exclude(panel_message_id=""):
        try:
            api.edit_message(seat.channel_id, seat.panel_message_id, {"content": text, "components": []})
        except api.DiscordError as error:
            if error.status not in {403, 404}:
                raise
        DiscordSeat.objects.filter(pk=seat.pk).update(panel_message_id="")


# Handlers ---------------------------------------------------------------------

def setup_guild(job):
    guild = DiscordGuild.objects.get(pk=job.data["guild"])
    with translation.override(guild.language):
        try:
            info = api.call("GET", f"/guilds/{guild.guild_id}")
            guild.name = str(info.get("name") or "")[:100]
        except api.DiscordError as error:
            if error.status in {403, 404}:
                raise
        for field in ("category_id", "lobby_channel_id"):
            if getattr(guild, field):
                try:
                    api.call("GET", f"/channels/{getattr(guild, field)}")
                except api.DiscordError as error:
                    if error.status != 404:
                        raise
                    setattr(guild, field, "")
        if not guild.category_id:
            guild.category_id = api.create_channel(guild.guild_id, "EnvoyAtlas", kind=api.CATEGORY,
                                                   reason="EnvoyAtlas setup")["id"]
            guild.save()
        if not guild.lobby_channel_id:
            channel = api.create_channel(guild.guild_id, gettext("envoyatlas-lobby"), parent_id=guild.category_id,
                                         topic=gettext("Påmelding til Diplomacy-partier. Lag et parti med /game new."),
                                         reason="EnvoyAtlas setup")
            guild.lobby_channel_id = channel["id"]
            guild.save()
            api.send_message(guild.lobby_channel_id, ui.message("", embeds=[ui.embed(
                gettext("Velkommen til EnvoyAtlas"),
                gettext("Her spiller dere Diplomacy på Discord. `/game new` lager et parti, og påmeldingen skjer her. "
                        "Når alle land har en spiller, får partiet egne kanaler for kart, chat, tale og ordre. "
                        "`/envoyatlas help` forklarer resten."), colour_value=0x2C6E7F)]))
        guild.save()
    with translation.override(job.data.get("language") or guild.language):
        _answer(job, "✅ " + gettext("EnvoyAtlas er satt opp. Lobbyen er <#%(channel)s>. Medlemmene lager partier med /game new.")
                % {"channel": guild.lobby_channel_id})


def _answer(job, text, *, files=None):
    """Edit the "thinking…" answer; an expired answer (15 minutes) is skipped."""
    if not job.data.get("token"):
        return
    body = ui.message(text)
    if files:
        body = _with_picture(body, files[0][0])
    try:
        api.edit_original(job.data["token"], body, files=files)
    except api.DiscordError as error:
        if error.status not in {401, 403, 404}:
            raise


def lobby(job):
    game = _game(job)
    if not game.lobby_channel_id:
        return
    with translation.override(game.guild.language):
        body = lobby_message(game)
        if game.lobby_message_id:
            try:
                api.edit_message(game.lobby_channel_id, game.lobby_message_id, body)
                return
            except api.DiscordError as error:
                if error.status != 404:
                    raise
        sent = api.send_message(game.lobby_channel_id, body)
        DiscordGame.objects.filter(pk=game.pk).update(lobby_message_id=sent["id"])


def channels(job):
    game = _game(job)
    party, guild_id = game.party, game.guild.guild_id
    players = list(party.participants.filter(surrendered_at__isnull=True).exclude(nation=None).exclude(nation="").select_related("user"))
    accounts = _accounts([row.user for row in players])
    ids = [accounts[row.user_id] for row in players if row.user_id in accounts]
    bot = {"id": str(settings.DISCORD_APPLICATION_ID), "type": 1, "allow": str(api.TALK | api.VOICE | api.MANAGE_CHANNELS), "deny": "0"}
    reason = "EnvoyAtlas game"
    with translation.override(game.guild.language):
        if not game.category_id:
            game.category_id = api.create_channel(guild_id, party.name, kind=api.CATEGORY, reason=reason)["id"]
            DiscordGame.objects.filter(pk=game.pk).update(category_id=game.category_id)
        if not game.map_channel_id:
            rows = [{"id": guild_id, "type": 0, "allow": "0", "deny": str(api.SEND_MESSAGES)}, bot]
            game.map_channel_id = api.create_channel(guild_id, gettext("kart"), parent_id=game.category_id, overwrites=rows, reason=reason,
                                                     topic=gettext("Kart og resultater for «%(name)s». Bare boten skriver her.") % {"name": party.name})["id"]
            DiscordGame.objects.filter(pk=game.pk).update(map_channel_id=game.map_channel_id)
        if not game.public_channel_id:
            rows = [{"id": guild_id, "type": 0, "allow": "0", "deny": str(api.SEND_MESSAGES)}, bot]
            rows += [{"id": member, "type": 1, "allow": str(api.TALK), "deny": "0"} for member in ids]
            game.public_channel_id = api.create_channel(guild_id, gettext("felles"), parent_id=game.category_id, overwrites=rows, reason=reason,
                                                        topic=gettext("Felles forhandlinger. Alle kan lese, spillerne skriver.")
                                                        )["id"]
            DiscordGame.objects.filter(pk=game.pk).update(public_channel_id=game.public_channel_id)
        if not game.voice_channel_id:
            rows = [{"id": guild_id, "type": 0, "allow": "0", "deny": str(api.CONNECT)}, bot]
            rows += [{"id": member, "type": 1, "allow": str(api.VOICE), "deny": "0"} for member in ids]
            game.voice_channel_id = api.create_channel(guild_id, gettext("Forhandlinger"), kind=api.VOICE_CHANNEL,
                                                       parent_id=game.category_id, overwrites=rows, reason=reason)["id"]
            DiscordGame.objects.filter(pk=game.pk).update(voice_channel_id=game.voice_channel_id)
        from .discord_orders import nation_row
        for row in players:
            seat, _ = DiscordSeat.objects.get_or_create(game=game, nation=row.nation, defaults={"user": row.user})
            if seat.user_id != row.user_id:
                seat.user = row.user
                seat.save(update_fields=["user"])
            if seat.channel_id or row.user_id not in accounts:
                continue
            with translation.override(_language(row.user)):
                name = gettext("ordre") + "-" + _slug(nation_row(party, row.nation).get("name", row.nation))
                topic = gettext("Ordrene dine i «%(name)s». Bare du og serverens administratorer ser denne kanalen.") % {"name": party.name}
            seat.channel_id = api.create_channel(guild_id, name, parent_id=game.category_id, topic=topic, reason=reason,
                                                 overwrites=api.private_overwrites(guild_id, [accounts[row.user_id]]))["id"]
            seat.save(update_fields=["channel_id"])


def phase(job):
    from . import discord_map
    from .discord_orders import panel
    from .gameplay import phase_action_nations, phase_key
    from .play_screen import phase_label
    game = _game(job)
    party = game.party
    if not game.map_channel_id:
        raise Retry(5)
    with translation.override(game.guild.language):
        _post_results(game, party)
        if party.status != "running" or phase_key(party) != job.data.get("phase"):
            return
        if not job.data.get("map"):
            text = gettext("**Ny fase: %(phase)s**") % {"phase": phase_label(party.position_data.get("phase"))}
            if party.phase_deadline:
                text += "\n" + gettext("Frist: %(time)s (%(left)s)") % {"time": ui.timestamp(party.phase_deadline, "F"),
                                                                         "left": ui.timestamp(party.phase_deadline, "R")}
            from .fog import fog_active
            if fog_active(party):
                api.send_message(game.map_channel_id, ui.message(text))
            else:
                api.send_message(game.map_channel_id, _with_picture(ui.message(text), "kart.png"),
                                 files=_picture("kart.png", discord_map.render(party)))
            job.data["map"] = True
            _progress(job)
    acting = phase_action_nations(party)
    active = set(party.participants.filter(surrendered_at__isnull=True).values_list("user_id", "nation"))
    accounts = _accounts([seat.user for seat in game.seats.select_related("user")])
    done = set(job.data.get("panels") or [])
    for seat in game.seats.select_related("user"):
        if seat.nation in done or not seat.channel_id:
            continue
        with translation.override(_language(seat.user)):
            if seat.panel_message_id:
                try:
                    api.edit_message(seat.channel_id, seat.panel_message_id,
                                     {"content": gettext("Denne fasen er over."), "components": []})
                except api.DiscordError as error:
                    if error.status not in {403, 404}:
                        raise
                DiscordSeat.objects.filter(pk=seat.pk).update(panel_message_id="")
            if (seat.user_id, seat.nation) in active and seat.nation in acting:
                sent = api.send_message(seat.channel_id, panel(game, party, seat.nation, mention=accounts.get(seat.user_id)))
                DiscordSeat.objects.filter(pk=seat.pk).update(panel_message_id=sent["id"])
        done.add(seat.nation)
        job.data["panels"] = sorted(done)
        _progress(job)


def battles(job):
    """The round waits for the game master (home/battles.py): who meets whom."""
    from .battles import screen
    from .gameplay import phase_key
    game = _game(job)
    party = game.party
    if not game.map_channel_id:
        raise Retry(5)
    with translation.override(game.guild.language):
        view = screen(party)
        if view is None or phase_key(party) != job.data.get("phase"):
            return
        lines = ["\n".join([f"**{row['title']}**"] + [" – ".join(filter(None, (f"• {side['nation']}: {side['text']}", side["supports"]))) for side in row["sides"]])
                 for row in view["rows"]]
        api.send_message(game.map_channel_id, ui.message("⚔️ " + view["text"], embeds=[ui.embed(gettext("Slagene i denne runden"), "\n\n".join(lines)[:4000])]))


def finish(job):
    from . import discord_map
    from .party_results import result_summary, winner_labels
    game = _game(job)
    party = game.party
    with translation.override(game.guild.language):
        if game.map_channel_id:
            _post_results(game, party)
            if party.status == "finished" and not job.data.get("map"):
                text = "🏁 " + gettext("**Partiet er ferdig.**") + " " + result_summary(winner_labels(party))
                api.send_message(game.map_channel_id, _with_picture(ui.message(text), "slutt.png"),
                                 files=_picture("slutt.png", discord_map.render(party)))
                job.data["map"] = True
                _progress(job)
        _close_panels(game, gettext("Partiet er ferdig.") if party.status == "finished" else gettext("Partiet er avlyst."))
    enqueue("lobby", {"game": game.pk}, key=f"lobby-end:{game.pk}")


def map_picture(job):
    from . import discord_map
    from .play_screen import phase_label
    game = _game(job)
    party = game.party
    nation = job.data.get("nation") or None
    with translation.override(job.data.get("language") or game.guild.language):
        if party.status == "running":
            text = phase_label(party.position_data.get("phase"))
            if nation:
                text += " · " + gettext("Ordrene dine er tegnet inn. Bare du ser dette bildet.")
        else:
            text = party.name
        _answer(job, text, files=_picture("kart.png", discord_map.render(party, nation=nation)))


def press(job):
    from .discord_orders import nation_row
    game = _game(job)
    party = game.party
    nations = [job.data.get("nation")] + [nation for nation in job.data.get("nations") or [] if nation != job.data.get("nation")]
    seats = {row.nation: row for row in party.participants.filter(surrendered_at__isnull=True, nation__in=nations).select_related("user")}
    creator = seats.get(job.data.get("nation"))
    if creator is None or creator.user_id != job.data.get("user") or len(seats) < 2 or party.status != "running":
        with translation.override(job.data.get("language") or game.guild.language):
            _answer(job, gettext("Samtalen kunne ikke lages. Bare aktive spillere kan være med."))
        return
    accounts = _accounts([row.user for row in seats.values()])
    ids = [accounts[row.user_id] for nation, row in seats.items() if row.user_id in accounts]
    names = [nation_row(party, nation).get("name", nation) for nation in nations if nation in seats]
    with translation.override(game.guild.language):
        title = gettext("samtale") + "-" + "-".join(_slug(name) for name in names)
        if not job.data.get("text"):
            job.data["text"] = api.create_channel(game.guild.guild_id, title[:95], parent_id=game.category_id,
                                                  overwrites=api.private_overwrites(game.guild.guild_id, ids),
                                                  topic=gettext("Privat samtale i «%(name)s» mellom %(names)s.") % {
                                                      "name": party.name, "names": ", ".join(names)}, reason="EnvoyAtlas talk")["id"]
            _progress(job)
        if not job.data.get("voice"):
            job.data["voice"] = api.create_channel(game.guild.guild_id, title[:95], kind=api.VOICE_CHANNEL, parent_id=game.category_id,
                                                   overwrites=api.private_overwrites(game.guild.guild_id, ids, voice=True),
                                                   reason="EnvoyAtlas talk")["id"]
            _progress(job)
        if not job.data.get("saved"):
            DiscordPressChannel.objects.create(game=game, name=title[:100], nations=[nation for nation in nations if nation in seats],
                                               channel_id=job.data["text"], voice_channel_id=job.data["voice"], created_by=creator.user)
            body = ui.message(" ".join(f"<@{member}>" for member in ids) + " " + gettext("Her kan dere snakke privat. Talekanalen har samme navn."))
            body["allowed_mentions"] = {"parse": [], "users": ids[:100]}
            api.send_message(job.data["text"], body)
            job.data["saved"] = True
            _progress(job)
    with translation.override(job.data.get("language") or game.guild.language):
        _answer(job, "✅ " + gettext("Samtalen er klar: <#%(channel)s>") % {"channel": job.data["text"]})


def invite(job):
    game = _game(job)
    if game.party.status != "waiting":
        return
    if not game.lobby_message_id:
        raise Retry(5)
    member, inviter = str(job.data.get("member")), str(job.data.get("inviter"))
    link = f"https://discord.com/channels/{game.guild.guild_id}/{game.lobby_channel_id}/{game.lobby_message_id}"
    with translation.override(game.guild.language):
        body = ui.message(gettext("<@%(member)s>, <@%(inviter)s> inviterer deg til «%(name)s». Velg land her: %(link)s") % {
            "member": member, "inviter": inviter, "name": game.party.name, "link": link}, mention=member)
    api.send_message(game.lobby_channel_id, body)


def notify(job):
    """One notification as a Discord message: in the player's order channel
    for a Discord game, otherwise as a direct message."""
    from .notification_models import Notification
    from .notifications import render
    notification = Notification.objects.select_related("user", "party").filter(pk=job.data.get("notification")).first()
    account = DiscordAccount.objects.filter(user=notification.user).first() if notification else None
    if not notification or not account:
        return
    with translation.override(_language(notification.user)):
        title, text, path = render(notification, lambda deadline: ui.timestamp(deadline, "F"))
        button = ui.row(ui.button(gettext("Åpne"), url=ui.site(path)))
        channel = job.data.get("channel")
        try:
            if channel:
                api.send_message(channel, ui.message(f"<@{account.discord_id}> **{title}**\n{text}", components=[button], mention=account.discord_id))
            else:
                api.send_message(api.direct_message_channel(account.discord_id), ui.message(f"**{title}**\n{text}", components=[button]))
        except api.DiscordError as error:
            if error.status == 403 and not channel:
                # The person does not accept direct messages from the bot.
                DiscordAccount.objects.filter(pk=account.pk).update(direct_messages=False)
                Notification.objects.filter(pk=notification.pk).update(discord_status="blocked")
                return
            raise
    Notification.objects.filter(pk=notification.pk).update(discord_status="sent")


def substitute_post(job):
    """A country that needs a new player, in the official server's
    «looking-for-substitute» channel (home/substitutes.py, 21 December 2026).
    Skipped when the country was taken or reopened before the job ran."""
    from .models import Party
    from .substitutes import _discord_channel, discord_text, open_nations
    party = Party.objects.filter(pk=job.data.get("party")).first()
    nation = job.data.get("nation")
    if job.data.get("message") or not party or party.status != "running" or nation not in open_nations(party):
        return
    if (party.phase_meta.get("substitutes") or {}).get("openings", {}).get(nation) != job.data.get("opening"):
        return
    channel = job.data.get("channel") or _discord_channel()
    if not channel:
        return
    # The official server is English.
    with translation.override("en-gb"):
        text = discord_text(party, nation)
        button = ui.row(ui.button(gettext("Ta over landet"), url=ui.site(reverse("party_lobby", kwargs={"party_id": party.pk}))))
    message = api.send_message(channel, ui.message(text, components=[button]))
    job.data.update(channel=channel, message=str((message or {}).get("id", "")))
    _progress(job)


def substitute_close(job):
    """The post for a country that was taken or is no longer open says so."""
    from .models import Party
    from .substitutes import discord_text
    post = DiscordJob.objects.filter(key=job.data.get("post")).first()
    data = post.data if post else {}
    party = Party.objects.filter(pk=job.data.get("party")).first()
    if not party or not data.get("message") or not data.get("channel"):
        return
    with translation.override("en-gb"):
        text = discord_text(party, job.data.get("nation"), closed="taken" if job.data.get("taken") else "closed")
    try:
        api.edit_message(data["channel"], data["message"], ui.message(text, components=[]))
    except api.DiscordError as error:
        if error.status == 404:
            return  # A moderator deleted the post.
        raise


HANDLERS = {"setup_guild": setup_guild, "lobby": lobby, "channels": channels, "phase": phase, "battles": battles, "finish": finish,
            "map": map_picture, "press": press, "invite": invite, "notify": notify,
            "substitute_post": substitute_post, "substitute_close": substitute_close}


def notification_status(notification, wanted):
    """Called when a notification is sent: queue a Discord message if it fits."""
    if not api.enabled():
        return "off"
    account = DiscordAccount.objects.filter(user=notification.user).first()
    if not account:
        return "none"
    game = DiscordGame.objects.filter(party=notification.party).first() if notification.party_id else None
    if game and notification.kind in {"game_start", "new_phase", "game_end"}:
        # The game's own channels already say this, with a mention.
        return "game"
    if not wanted:
        return "off"
    if game and notification.kind == "deadline":
        seat = DiscordSeat.objects.filter(game=game, user=notification.user).exclude(channel_id="").first()
        if seat:
            enqueue("notify", {"notification": notification.pk, "channel": seat.channel_id}, key=f"notify:{notification.pk}")
            return "queued"
    if not account.direct_messages:
        return "off"
    enqueue("notify", {"notification": notification.pk}, key=f"notify:{notification.pk}")
    return "queued"
