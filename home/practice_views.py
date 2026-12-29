"""Pages for «Øv mot datamaskinen» (home/practice.py)."""
from urllib.parse import urlencode
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .battles import locked_message
from .catalog import chosen_setup, decorate_catalog_item, published_setup_view, setup_choices
from .compression import compressed_page
from .display_time import display_phase
from .models import PracticeGame
from .practice import (KEEP_DAYS, MAX_GAMES, continue_practice, delete_practice, games_for, play_round, player_nation,
                       restart_practice, start_practice)
from .practice_models import LEVELS, LEVEL_TEXTS, SOLO

LISTED_SETUPS = 60


def _setup_id(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _countries(data):
    centers = list(data.get("supply_centers", {}).values())
    return [{"id": row["id"], "name": row["name"], "color": row.get("color", "#777777"), "centers": centers.count(row["id"])}
            for row in data.get("nations", [])]


@never_cache
@compressed_page
@require_http_methods(["GET", "POST"])
def practice_home(request):
    """Choose a map, a country and a level. Everyone can look; playing needs an account."""
    user = request.user
    setups = setup_choices(user)
    values = request.POST if request.method == "POST" else request.GET
    choice = {key: values.get(key, "")[:200] for key in ("setup", "nation", "level", "battles")}
    if request.method == "POST":
        if not user.is_authenticated:
            back = reverse("practice_home") + "?" + urlencode({key: value for key, value in choice.items() if value})
            return redirect(reverse("login") + "?" + urlencode({"next": back}))
        setup = setups.filter(pk=_setup_id(choice["setup"])).first()
        try:
            if setup is None:
                raise ValueError(gettext('Velg et kart fra listen.'))
            party = start_practice(user, published_setup_view(user, setup), choice["nation"], choice["level"],
                                   decide_battles=choice["battles"] == "yes")
        except (ValueError, OperationalError) as error:
            messages.error(request, str(error))
        else:
            return redirect("practice_game", party_id=party.pk)
        return redirect(reverse("practice_home") + "?" + urlencode({key: value for key, value in choice.items() if value}))
    games = []
    if user.is_authenticated:
        from .play_screen import phase_label
        games = list(games_for(user))
        for game in games:
            game.phase_text = (gettext('Ferdig') if game.party.status == "finished"
                               else phase_label(display_phase(game.party, game.party.position_data.get("phase", {}))))
    # The page shows names and one stored preview; no map is fetched for it.
    listed = list(setups[:LISTED_SETUPS])
    for row in listed:
        row.catalog_name = row._name
    setup = chosen_setup(user, setups, _setup_id(choice["setup"])) or (chosen_setup(user, setups, listed[0].pk) if listed else None)
    if setup is not None:
        decorate_catalog_item(request, "setup", setup)
        if setup.pk not in {row.pk for row in listed}:
            listed.append(setup)
    countries = _countries(setup._setup_data) if setup is not None else []
    nation = choice["nation"] if choice["nation"] in {row["id"] for row in countries} else ""
    level = choice["level"] if choice["level"] in {*dict(LEVELS), SOLO} else "easy" if not games else SOLO if games[0].solo else games[0].level
    return render(request, "home/practice_home.html", {
        # What a shared link and a search engine show for this page.
        "share_title": gettext("Øv på Diplomacy mot datamaskinen") + " · EnvoyAtlas",
        "share_description": gettext("Spill Diplomacy alene i nettleseren, gratis og uten frist. Velg kart, land og vanskelighetsgrad, så styrer datamaskinen de andre landene."),
        "games": games, "setups": listed, "setup": setup, "countries": countries, "chosen_nation": nation,
        "levels": [{"id": key, "name": name, "text": LEVEL_TEXTS[key]} for key, name in LEVELS], "chosen_level": level, "solo_level": SOLO, "chosen_battles": choice["battles"] == "yes",
        "full": len(games) >= MAX_GAMES, "max_games": MAX_GAMES, "keep_days": KEEP_DAYS})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def practice_game(request, party_id):
    """The ordinary play screen for the one person in a practice game."""
    from .gameplay_views import _play_context, _save_action
    game = get_object_or_404(PracticeGame.objects.select_related("party").defer("party__geometry_snapshot"), party_id=party_id, user=request.user)
    party = game.party
    nation, chosen = player_nation(party), request.POST.get("nation") or request.GET.get("nation", "")
    if game.solo and chosen in {row["id"] for row in party.setup_snapshot.get("nations", [])}:
        nation = chosen
    simple_play_view = request.GET.get("view") == "orders"
    query = {**({"view": "orders"} if simple_play_view else {}), **({"nation": nation} if game.solo else {})}
    here = reverse("practice_game", kwargs={"party_id": party.pk}) + ("?" + urlencode(query) if query else "")
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "round":
                played = play_round(party.pk, request.user, request.POST.get("phase_key", ""))
                messages.success(request, locked_message(played) or gettext('Runden er avgjort.'))
            elif action == "continue":
                continue_practice(party.pk, request.user)
                messages.success(request, gettext('Partiet fortsetter uten seierskrav.'))
            elif action in {"restart", "remove"}:
                if request.POST.get("confirm") != "yes":
                    raise ValueError(gettext('Kryss av for å bekrefte.'))
                if action == "remove":
                    delete_practice(party.pk, request.user)
                    messages.success(request, gettext('Øvingspartiet er slettet.'))
                    return redirect("practice_home")
                restart_practice(party.pk, request.user)
                messages.success(request, gettext('Øvingspartiet er startet på nytt.'))
            else:
                messages.success(request, _save_action(request, party, nation) or gettext('Ordren er lagret.'))
        except (ValueError, OSError, OperationalError, PermissionError) as error:
            messages.error(request, str(error))
        return redirect(here)
    return render(request, "home/gameplay.html", {**_play_context(party, nation, practice=game),
                                                  "simple_play_view": simple_play_view})
